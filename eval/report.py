"""Turn a results file into the headline table.

    python -m eval.report eval/results/reporting.jsonl
    python -m eval.report eval/results/reporting.jsonl --out eval/results/reporting.md

For each strategy: is it as good as sending the whole history, and if so, how
many tokens does it save?
"""

import argparse
import json
import random
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import mean

from app.context.compose import STRATEGIES

# Every arm is compared with this one.
BASELINE = "FullInheritance"

# An arm counts as "as good" only if the low end of its interval is above this.
# Fixed before any run, and never moved after seeing the numbers.
MARGIN = -0.25

BOOTSTRAP_SAMPLES = 10_000

# A score this low or lower gets listed with the judge's reason.
LOW_SCORE = 2


def read_rows(path: Path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def bootstrap_interval(values: list[float], samples: int = BOOTSTRAP_SAMPLES, seed: int = 0):
    """A 95% range for the mean of `values`.

    Draw len(values) of them at random, with repeats allowed, and take the
    mean. Do that many times. The middle 95% of those means is the range.
    Seeded, so the same results always give the same range.
    """

    if not values:
        raise ValueError("no values to resample")

    rng = random.Random(seed)
    count = len(values)
    # sum / count rather than statistics.mean, which is exact but far too slow
    # to call ten thousand times.
    means = sorted(sum(rng.choices(values, k=count)) / count for _ in range(samples))

    return means[int(samples * 0.025)], means[int(samples * 0.975) - 1]


@dataclass(frozen=True)
class ArmSummary:
    strategy: str
    scenarios: int
    mean_score: float
    mean_input: float | None
    mean_output: float | None
    # The four below are None for the baseline, which is not compared with itself.
    mean_difference: float | None
    low: float | None
    high: float | None
    quality_held: bool | None
    input_saved: float | None
    total_saved: float | None


def _mean_or_none(values):
    # A missing count means the provider never reported one, so it is left
    # out. Counting it as zero would make that answer look free.
    present = [value for value in values if value is not None]
    return mean(present) if present else None


def _per_scenario(rows):
    """strategy -> scenario -> (mean score, mean input, mean output),
    each averaged over that scenario's repeats."""

    grouped = defaultdict(lambda: defaultdict(list))
    for row in rows:
        grouped[row["strategy"]][row["scenario_id"]].append(row)

    return {
        strategy: {
            scenario: (
                mean(r["score"] for r in repeats),
                _mean_or_none(r["input_tokens"] for r in repeats),
                _mean_or_none(r["output_tokens"] for r in repeats),
            )
            for scenario, repeats in by_scenario.items()
        }
        for strategy, by_scenario in grouped.items()
    }


def _saving(arm, base):
    if arm is None or base is None or base == 0:
        return None
    return 1 - arm / base


def summarize(rows: list[dict]):
    table = _per_scenario(rows)
    baseline = table.get(BASELINE, {})
    summaries = []

    for strategy in STRATEGIES:
        scenarios = table.get(strategy)
        if not scenarios:
            continue

        if strategy == BASELINE:
            means = list(scenarios.values())
            summaries.append(
                ArmSummary(
                    strategy=strategy,
                    scenarios=len(means),
                    mean_score=mean(m[0] for m in means),
                    mean_input=_mean_or_none(m[1] for m in means),
                    mean_output=_mean_or_none(m[2] for m in means),
                    mean_difference=None,
                    low=None,
                    high=None,
                    quality_held=None,
                    input_saved=None,
                    total_saved=None,
                )
            )
            continue

        # Only scenarios both arms answered can be compared side by side.
        shared = [s for s in scenarios if s in baseline]
        if not shared:
            continue

        arm = [scenarios[s] for s in shared]
        base = [baseline[s] for s in shared]

        # Paired: each scenario's score minus the baseline's on that same
        # scenario. Scenarios differ in difficulty far more than arms do, so
        # comparing two plain averages would bury the difference under that.
        differences = [a[0] - b[0] for a, b in zip(arm, base)]
        low, high = bootstrap_interval(differences)

        # The saving is worked out per scenario and then averaged, so one very
        # long scenario cannot decide the number on its own.
        input_saved = [_saving(a[1], b[1]) for a, b in zip(arm, base)]
        total_saved = [
            _saving(
                None if a[1] is None or a[2] is None else a[1] + a[2],
                None if b[1] is None or b[2] is None else b[1] + b[2],
            )
            for a, b in zip(arm, base)
        ]

        summaries.append(
            ArmSummary(
                strategy=strategy,
                scenarios=len(shared),
                mean_score=mean(a[0] for a in arm),
                mean_input=_mean_or_none(a[1] for a in arm),
                mean_output=_mean_or_none(a[2] for a in arm),
                mean_difference=mean(differences),
                low=low,
                high=high,
                quality_held=low > MARGIN,
                input_saved=_mean_or_none(input_saved),
                total_saved=_mean_or_none(total_saved),
            )
        )

    return summaries


def _number(value, places=2):
    return "—" if value is None else f"{value:+.{places}f}"


def _tokens(value):
    return "—" if value is None else f"{value:,.0f}"


def _percent(value):
    return "—" if value is None else f"{value:.0%}"


def render(summaries: list[ArmSummary], rows: list[dict]):
    lines = [
        "# Eval results",
        "",
        f"Each strategy against {BASELINE}. Quality holds when the low end of the "
        f"95% interval on the score difference is above {MARGIN}. A token saving "
        "is claimed only where quality holds.",
        "",
        "| Strategy | Scenarios | Mean score | Difference | 95% interval | Quality held "
        "| Input tokens | Output tokens | Input saved | Total saved |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    for s in summaries:
        if s.quality_held is None:
            held, interval, input_saved, total_saved = "baseline", "—", "—", "—"
        else:
            held = "yes" if s.quality_held else "no"
            interval = f"{_number(s.low)} to {_number(s.high)}"
            if s.quality_held:
                input_saved, total_saved = _percent(s.input_saved), _percent(s.total_saved)
            else:
                input_saved = total_saved = "not claimed"

        lines.append(
            f"| {s.strategy} | {s.scenarios} | {s.mean_score:.2f} "
            f"| {_number(s.mean_difference)} | {interval} | {held} "
            f"| {_tokens(s.mean_input)} | {_tokens(s.mean_output)} "
            f"| {input_saved} | {total_saved} |"
        )

    low_rows = sorted(
        (r for r in rows if r["score"] <= LOW_SCORE),
        key=lambda r: (r["strategy"], r["scenario_id"], r["repeat"]),
    )
    lines += ["", f"## Answers scored {LOW_SCORE} or lower", ""]
    if low_rows:
        lines += [
            f"- **{r['strategy']}** on `{r['scenario_id']}` (repeat {r['repeat']}), "
            f"scored {r['score']}: {r['reason']}"
            for r in low_rows
        ]
    else:
        lines.append("None.")

    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", type=Path)
    parser.add_argument("--out", type=Path, help="write the report here instead of printing it")
    args = parser.parse_args()

    rows = read_rows(args.results)
    text = render(summarize(rows), rows)

    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
