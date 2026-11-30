"""Run the eval: answer and judge every scenario in one split.

    python -m eval.run --split tuning --out eval/results/tuning.jsonl
    python -m eval.run --split tuning --out eval/results/smoke.jsonl --fake

Each scenario is saved as soon as it is judged, and a rerun with the same
--out skips whatever is already in the file. So a run that crashes halfway is
finished by running the same command again, without paying twice.
--fake uses the fake client for everything: free, for checking the plumbing.
"""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.db import async_session_factory, engine
from app.llm.base import LLMClient
from app.llm.fake import FakeLLMClient
from app.llm.openai_client import OpenAIClient
from app.models.user import User
from eval.judge import JudgeReplyInvalid, judge_answer
from eval.runner import run_scenario
from eval.scenario import Scenario, load_scenarios

# The account every eval conversation belongs to, so they stay out of anyone
# else's sidebar.
EVAL_EMAIL = "eval-runner@example.com"

# A judge reply that is not a usable score is asked for again this many times
# in total before the run gives up.
JUDGE_ATTEMPTS = 3


async def eval_user(session: AsyncSession):
    user = await session.scalar(select(User).where(User.email == EVAL_EMAIL))

    if user is None:
        # "!" is not a hash any password can match, so nobody can log in as it.
        user = User(email=EVAL_EMAIL, password_hash="!")
        session.add(user)
        await session.commit()

    return user


def done_keys(out: Path):
    """Every (scenario, repeat) already saved in the results file."""

    if not out.exists():
        return set()

    keys = set()
    for line in out.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            keys.add((row["scenario_id"], row["repeat"]))

    return keys


async def _judge(judge: LLMClient, scenario: Scenario, answer: str):
    for attempt in range(1, JUDGE_ATTEMPTS + 1):
        try:
            return await judge_answer(judge, scenario, answer)
        except JudgeReplyInvalid:
            if attempt == JUDGE_ATTEMPTS:
                raise


async def run_one(
    session: AsyncSession,
    llm: LLMClient,
    judge: LLMClient,
    user: User,
    scenario: Scenario,
    repeat: int,
):
    """One scenario, once: five answers, each with its score."""

    run = await run_scenario(session, llm, user, scenario)

    # The judge touches no database either, so all five are judged at once.
    verdicts = await asyncio.gather(
        *(_judge(judge, scenario, arm.answer) for arm in run.arms)
    )

    rows = []
    for arm, verdict in zip(run.arms, verdicts):
        rows.append(
            {
                "scenario_id": run.scenario_id,
                "split": run.split,
                "repeat": repeat,
                **asdict(arm),
                "score": verdict.score,
                "reason": verdict.reason,
            }
        )

    return rows


async def run_eval(
    session_factory: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    judge: LLMClient,
    scenarios: list[Scenario],
    repeats: int,
    out: Path,
):
    out.parent.mkdir(parents=True, exist_ok=True)
    done = done_keys(out)

    async with session_factory() as session:
        user_id = (await eval_user(session)).id

    for scenario in scenarios:
        for repeat in range(1, repeats + 1):
            if (scenario.id, repeat) in done:
                continue

            # A fresh session for each one, so nothing left over from the last
            # scenario can leak into this one.
            async with session_factory() as session:
                user = await session.get(User, user_id)
                rows = await run_one(session, llm, judge, user, scenario, repeat)

            # Written only once all five are judged, so the file never holds a
            # scenario with some strategies scored and others missing.
            with out.open("a", encoding="utf-8") as file:
                for row in rows:
                    file.write(json.dumps(row) + "\n")

            scores = "  ".join(f"{row['strategy']}={row['score']}" for row in rows)
            print(f"{scenario.id} #{repeat}  {scores}")


async def run(split: str, repeats: int, out: Path, fake: bool):
    if fake:
        llm = FakeLLMClient()
        judge = FakeLLMClient(chunks=['{"score": 3, "reason": "fake judge"}'])
    else:
        llm = OpenAIClient()
        judge = OpenAIClient(model=settings.judge_model)

    try:
        await run_eval(
            async_session_factory, llm, judge, load_scenarios(split), repeats, out
        )
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=["tuning", "reporting"], required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--fake", action="store_true", help="use the fake client: free, no real answers"
    )
    args = parser.parse_args()
    asyncio.run(run(args.split, args.repeats, args.out, args.fake))


if __name__ == "__main__":
    main()
