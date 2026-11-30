"""Find the settings for the two decay arms, on the tuning scenarios only.

    python -m eval.sweep --out eval/results/sweep.jsonl --report eval/results/sweep.md
    python -m eval.sweep --out eval/results/sweep-smoke.jsonl --fake

Tries every setting in the grid below and picks, for each arm, the cheapest
one whose answers were as good as full inheritance's. Those picks are then
frozen into the strategies before the reporting run. Like the eval run, it
saves as it goes and a rerun skips whatever is already saved.
"""

import argparse
import asyncio
import json
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.context.decay import TieredDecay
from app.context.strategies import (
    FullInheritance,
    HierarchicalDecay,
    HierarchicalDecayWithRetrieval,
)
from app.core.config import settings
from app.core.db import async_session_factory, engine
from app.llm.base import LLMClient
from app.llm.fake import FakeLLMClient
from app.llm.openai_client import OpenAIClient
from app.models.user import User
from eval.report import BASELINE, ArmSummary, summarize
from eval.run import _judge, eval_user
from eval.runner import run_scenario
from eval.scenario import Scenario, load_scenarios

DECAY = "HierarchicalDecay"
RETRIEVAL = "HierarchicalDecayWithRetrieval"

# The grid. Chains in the scenarios are 6 to 12 messages deep, so a full depth
# past 4 would leave little to summarize.
FULL_DEPTHS = (1, 2, 3, 4)
SUMMARY_RATIOS = (0.10, 0.15, 0.25)
MAX_PROMOTIONS = (2, 10)

# The baseline does not depend on the summary length, so it is answered only
# alongside this one ratio instead of once per ratio.
BASELINE_RATIO = 0.15


@dataclass(frozen=True)
class Candidate:
    arm: str
    full_depth: int | None
    max_promotions: int | None

    @property
    def label(self):
        return f"{self.arm}|{self.full_depth}|{self.max_promotions}"


BASELINE_CANDIDATE = Candidate(BASELINE, None, None)


def candidates():
    grid = [Candidate(DECAY, depth, None) for depth in FULL_DEPTHS]
    grid += [
        Candidate(RETRIEVAL, depth, cap)
        for depth in FULL_DEPTHS
        for cap in MAX_PROMOTIONS
    ]
    return grid


def build(candidate: Candidate):
    if candidate.arm == BASELINE:
        return FullInheritance()

    tier = TieredDecay(full_depth=candidate.full_depth)

    # Keywords throughout: the retrieval strategy's second field is
    # `fraction`, so passing the cap by position would set the wrong thing
    # and nothing would complain.
    if candidate.arm == DECAY:
        return HierarchicalDecay(decay=tier)

    return HierarchicalDecayWithRetrieval(
        decay=tier, max_promotions=candidate.max_promotions
    )


@contextmanager
def summary_ratio(value: float):
    """Summarize at this share of each message's length while inside.

    The summarizer reads the ratio from settings, so the sweep changes the
    setting for the length of one run and always puts it back after.
    """

    before = settings.summary_ratio
    settings.summary_ratio = value
    try:
        yield
    finally:
        settings.summary_ratio = before


def _done_keys(out: Path):
    if not out.exists():
        return set()

    keys = set()
    for line in out.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            keys.add((row["scenario_id"], row["repeat"], row["summary_ratio"]))

    return keys


async def run_group(
    session: AsyncSession,
    llm: LLMClient,
    judge: LLMClient,
    user: User,
    scenario: Scenario,
    repeat: int,
    ratio: float,
):
    """One scenario at one summary length: loaded and summarized once, then
    answered by every candidate from that same load."""

    group = candidates()
    if ratio == BASELINE_RATIO:
        group.append(BASELINE_CANDIDATE)

    by_label = {candidate.label: candidate for candidate in group}
    strategies = {candidate.label: build(candidate) for candidate in group}

    with summary_ratio(ratio):
        run = await run_scenario(session, llm, user, scenario, strategies)

    verdicts = await asyncio.gather(
        *(_judge(judge, scenario, arm.answer) for arm in run.arms)
    )

    rows = []
    for arm, verdict in zip(run.arms, verdicts):
        candidate = by_label[arm.strategy]
        rows.append(
            {
                "scenario_id": run.scenario_id,
                "split": run.split,
                "repeat": repeat,
                **asdict(arm),
                # The real strategy name, so the report's maths can read it.
                "strategy": candidate.arm,
                "arm": candidate.arm,
                "full_depth": candidate.full_depth,
                "summary_ratio": ratio,
                "max_promotions": candidate.max_promotions,
                "score": verdict.score,
                "reason": verdict.reason,
            }
        )

    return rows


async def run_sweep(
    session_factory: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    judge: LLMClient,
    scenarios: list[Scenario],
    repeats: int,
    out: Path,
    ratios: tuple[float, ...] = SUMMARY_RATIOS,
):
    out.parent.mkdir(parents=True, exist_ok=True)
    done = _done_keys(out)

    async with session_factory() as session:
        user_id = (await eval_user(session)).id

    for scenario in scenarios:
        for repeat in range(1, repeats + 1):
            for ratio in ratios:
                if (scenario.id, repeat, ratio) in done:
                    continue

                async with session_factory() as session:
                    user = await session.get(User, user_id)
                    rows = await run_group(
                        session, llm, judge, user, scenario, repeat, ratio
                    )

                with out.open("a", encoding="utf-8") as file:
                    for row in rows:
                        file.write(json.dumps(row) + "\n")

                print(f"{scenario.id} #{repeat} ratio {ratio}: {len(rows)} answers judged")


@dataclass(frozen=True)
class SettingResult:
    arm: str
    full_depth: int
    summary_ratio: float
    max_promotions: int | None
    summary: ArmSummary


def analyze(rows: list[dict]):
    """Every setting, each compared with the same baseline answers."""

    baseline = [row for row in rows if row["arm"] == BASELINE]

    groups = defaultdict(list)
    for row in rows:
        if row["arm"] != BASELINE:
            key = (row["arm"], row["full_depth"], row["summary_ratio"], row["max_promotions"])
            groups[key].append(row)

    results = []
    for key in sorted(groups, key=lambda k: (k[0], k[1], k[2], k[3] or 0)):
        summaries = summarize(baseline + groups[key])
        arm = next((s for s in summaries if s.strategy == key[0]), None)
        if arm is not None:
            results.append(SettingResult(*key, arm))

    return results


def choose(results: list[SettingResult], arm: str):
    """The cheapest setting for this arm that held quality, or None."""

    held = [r for r in results if r.arm == arm and r.summary.quality_held]
    if not held:
        return None

    return min(
        held,
        key=lambda r: (
            r.summary.mean_input if r.summary.mean_input is not None else float("inf"),
            -r.summary.mean_difference,
        ),
    )


def _setting(result: SettingResult):
    text = f"full_depth={result.full_depth}, summary_ratio={result.summary_ratio}"
    if result.max_promotions is not None:
        text += f", max_promotions={result.max_promotions}"
    return text


def render_sweep(results: list[SettingResult]):
    lines = ["# Tuning sweep", ""]

    for arm in (DECAY, RETRIEVAL):
        lines += [
            f"## {arm}",
            "",
            "| Full depth | Summary ratio | Max promotions | Mean score | Difference "
            "| 95% interval | Quality held | Input tokens | Input saved |",
            "|---|---|---|---|---|---|---|---|---|",
        ]

        for r in (r for r in results if r.arm == arm):
            s = r.summary
            lines.append(
                f"| {r.full_depth} | {r.summary_ratio} | {r.max_promotions or '—'} "
                f"| {s.mean_score:.2f} | {s.mean_difference:+.2f} "
                f"| {s.low:+.2f} to {s.high:+.2f} | {'yes' if s.quality_held else 'no'} "
                f"| {s.mean_input:,.0f} | {s.input_saved:.0%} |"
            )

        chosen = choose(results, arm)
        lines.append("")
        if chosen is None:
            lines.append("No setting held quality; the defaults stay.")
        else:
            lines.append(f"**Chosen:** {_setting(chosen)}")
        lines.append("")

    return "\n".join(lines)


async def run(out: Path, repeats: int, report: Path | None, fake: bool):
    if fake:
        llm = FakeLLMClient()
        judge = FakeLLMClient(chunks=['{"score": 3, "reason": "fake judge"}'])
    else:
        llm = OpenAIClient()
        judge = OpenAIClient(model=settings.judge_model)

    try:
        await run_sweep(
            async_session_factory, llm, judge, load_scenarios("tuning"), repeats, out
        )
    finally:
        await engine.dispose()

    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line.strip()]
    text = render_sweep(analyze(rows))

    if report is not None:
        report.write_text(text, encoding="utf-8")
        print(f"wrote {report}")
    else:
        print(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--report", type=Path, help="write the sweep table here")
    parser.add_argument(
        "--fake", action="store_true", help="use the fake client: free, no real answers"
    )
    args = parser.parse_args()
    asyncio.run(run(args.out, args.repeats, args.report, args.fake))


if __name__ == "__main__":
    main()
