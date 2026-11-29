"""The eval run: every scenario, every repeat, answered and judged, saved as it goes.

A real run costs money and takes a while, so the two things that matter most
here are that a crash loses nothing already paid for, and that rerunning never
pays for the same scenario twice.
"""

import json

import pytest
from sqlalchemy import func, select

from app.context.compose import STRATEGIES
from app.llm.base import Completed
from app.llm.fake import FakeLLMClient
from app.models.user import User
from eval.judge import JudgeReplyInvalid
from eval.run import EVAL_EMAIL, done_keys, run_eval
from eval.scenario import load_scenarios

ALL = load_scenarios()
TWO = [scenario for scenario in ALL if scenario.split == "tuning"][:2]
VERDICT = '{"score": 4, "reason": "fine"}'


class ScriptedJudge:
    """A judge that gives these replies in order, one per call."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    async def generate(self, system, messages):
        reply = self.replies[min(self.calls, len(self.replies) - 1)]
        self.calls += 1
        yield Completed(text=reply, input_tokens=10, output_tokens=5, model="judge")


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def go(session_factory, out, scenarios=TWO, repeats=2, judge=None):
    await run_eval(
        session_factory,
        FakeLLMClient(),
        judge or FakeLLMClient(chunks=[VERDICT]),
        scenarios,
        repeats,
        out,
    )


async def test_one_row_per_scenario_repeat_and_strategy(session_factory, tmp_path):
    out = tmp_path / "results.jsonl"

    await go(session_factory, out)

    rows = read_rows(out)
    assert len(rows) == len(TWO) * 2 * len(STRATEGIES)
    keys = {(row["scenario_id"], row["repeat"], row["strategy"]) for row in rows}
    assert len(keys) == len(rows)


async def test_a_row_carries_the_answer_its_cost_and_its_score(session_factory, tmp_path):
    out = tmp_path / "results.jsonl"

    await go(session_factory, out, scenarios=TWO[:1], repeats=1)

    row = read_rows(out)[0]
    assert row["split"] == "tuning"
    assert row["repeat"] == 1
    assert row["answer"]
    assert row["input_tokens"] > 0
    assert row["output_tokens"] > 0
    assert row["score"] == 4
    assert row["reason"] == "fine"
    assert row["degradations"] == []


async def test_the_folder_is_created(session_factory, tmp_path):
    out = tmp_path / "not" / "there" / "yet.jsonl"

    await go(session_factory, out, scenarios=TWO[:1], repeats=1)

    assert out.exists()


async def test_a_second_run_does_not_redo_anything(session_factory, tmp_path):
    out = tmp_path / "results.jsonl"
    await go(session_factory, out)
    before = read_rows(out)

    judge = FakeLLMClient(chunks=[VERDICT])
    await go(session_factory, out, judge=judge)

    assert read_rows(out) == before
    assert judge.calls == []


async def test_a_run_picks_up_where_it_stopped(session_factory, tmp_path):
    out = tmp_path / "results.jsonl"
    await go(session_factory, out, repeats=1)

    await go(session_factory, out, repeats=2)

    rows = read_rows(out)
    assert len(rows) == len(TWO) * 2 * len(STRATEGIES)
    assert {(row["scenario_id"], row["repeat"]) for row in rows} == {
        (scenario.id, repeat) for scenario in TWO for repeat in (1, 2)
    }


def test_done_keys_reads_what_is_already_saved(tmp_path):
    out = tmp_path / "results.jsonl"
    assert done_keys(out) == set()

    out.write_text(
        json.dumps({"scenario_id": "a", "repeat": 1}) + "\n\n"
        + json.dumps({"scenario_id": "a", "repeat": 2}) + "\n",
        encoding="utf-8",
    )
    assert done_keys(out) == {("a", 1), ("a", 2)}


async def test_one_eval_user_however_many_runs(session_factory, tmp_path):
    await go(session_factory, tmp_path / "one.jsonl", scenarios=TWO[:1], repeats=1)
    await go(session_factory, tmp_path / "two.jsonl", scenarios=TWO[:1], repeats=1)

    async with session_factory() as session:
        users = await session.scalar(
            select(func.count()).select_from(User).where(User.email == EVAL_EMAIL)
        )
    assert users == 1


async def test_an_unreadable_verdict_is_asked_again(session_factory, tmp_path):
    out = tmp_path / "results.jsonl"
    judge = ScriptedJudge(["not a verdict", VERDICT])

    await go(session_factory, out, scenarios=TWO[:1], repeats=1, judge=judge)

    assert all(row["score"] == 4 for row in read_rows(out))


async def test_a_judge_that_never_answers_properly_stops_the_run(
    session_factory, tmp_path
):
    """And writes nothing for that scenario, so a rerun does it in full rather
    than leaving it with some strategies scored and some not."""
    out = tmp_path / "results.jsonl"
    judge = ScriptedJudge(["not a verdict"])

    with pytest.raises(JudgeReplyInvalid):
        await go(session_factory, out, scenarios=TWO[:1], repeats=1, judge=judge)

    assert not out.exists() or read_rows(out) == []
