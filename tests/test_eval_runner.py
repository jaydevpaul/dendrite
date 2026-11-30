"""The eval runner: one scenario in, five answers out.

Everything here runs on the fake client, so it costs nothing. What it checks is
that each strategy really sent its own prompt, and that the summaries and
vectors existed before any strategy composed - otherwise the decay arms would
quietly fall back to full text and the comparison would be meaningless.
"""

import asyncio

import pytest
from sqlalchemy import func, select

from app.context.base import SUMMARY_MISSING
from app.context.compose import STRATEGIES
from app.core.config import settings
from app.llm.fake import DEFAULT_CHUNKS, FakeLLMClient, FakeLLMError
from app.models.message_embedding import MessageEmbedding
from app.models.message_summary import MessageSummary
from eval.runner import run_scenario
from eval.scenario import load_scenarios
from tests.graph_builders import new_user

ALL = load_scenarios()
FAKE_REPLY = "".join(DEFAULT_CHUNKS)


def by_id(scenario_id):
    return next(scenario for scenario in ALL if scenario.id == scenario_id)


def prompt_text(call):
    return "\n".join([call.system, *(message.content for message in call.messages)])


async def count(session, model, model_used):
    return await session.scalar(
        select(func.count()).select_from(model).where(model.model_used == model_used)
    )


async def test_every_strategy_answers_in_order(session):
    user = await new_user(session)
    scenario = by_id("dinner-for-twelve")

    run = await run_scenario(session, FakeLLMClient(), user, scenario)

    assert run.scenario_id == scenario.id
    assert run.split == scenario.split
    assert [arm.strategy for arm in run.arms] == list(STRATEGIES)


async def test_each_answer_and_its_token_counts_are_kept(session):
    user = await new_user(session)

    run = await run_scenario(session, FakeLLMClient(), user, by_id("dinner-for-twelve"))

    for arm in run.arms:
        assert arm.answer == FAKE_REPLY
        assert arm.input_tokens > 0
        assert arm.output_tokens > 0
        assert arm.model == "fake-model"


async def test_each_strategy_sends_its_own_prompt(session):
    """Five calls, five different prompts. If one prompt were reused for every
    arm, all five answers would be the same answer and the eval would compare
    nothing."""
    user = await new_user(session)
    scenario = by_id("dinner-for-twelve")
    llm = FakeLLMClient()

    run = await run_scenario(session, llm, user, scenario)

    assert len(llm.calls) == 5
    sent = {arm.strategy: prompt_text(call) for arm, call in zip(run.arms, llm.calls)}

    first_turn = scenario.turns[0].content
    assert first_turn in sent["FullInheritance"]
    assert first_turn not in sent["SpanOnly"]
    assert first_turn not in sent["ParentOnly"]
    assert scenario.branch.anchored_text in sent["SpanOnly"]
    assert len(set(sent.values())) >= 4


async def test_the_input_tokens_follow_the_prompt_size(session):
    user = await new_user(session)

    run = await run_scenario(session, FakeLLMClient(), user, by_id("dinner-for-twelve"))

    tokens = {arm.strategy: arm.input_tokens for arm in run.arms}
    assert tokens["SpanOnly"] < tokens["FullInheritance"]
    assert tokens["ParentOnly"] < tokens["FullInheritance"]


async def test_every_earlier_message_is_summarized_and_embedded_first(session):
    user = await new_user(session)
    scenario = by_id("dinner-for-twelve")

    await run_scenario(session, FakeLLMClient(), user, scenario)

    turns = len(scenario.turns)
    assert await count(session, MessageSummary, settings.summarization_model) == turns
    assert await count(session, MessageEmbedding, settings.embedding_model) == turns


async def test_the_decay_arms_find_every_summary(session):
    """The whole reason the runner summarizes before composing. A missing
    summary does not fail - the level just goes out in full - so this is the
    only place it would show."""
    user = await new_user(session)

    run = await run_scenario(session, FakeLLMClient(), user, by_id("trip-budget-revised"))

    for arm in run.arms:
        assert SUMMARY_MISSING not in arm.degradations, arm.strategy


async def test_the_question_itself_is_not_summarized(session):
    """It is what is being asked, not context for it."""
    user = await new_user(session)
    scenario = by_id("dinner-for-twelve")
    llm = FakeLLMClient()

    await run_scenario(session, llm, user, scenario)

    summarized = [text for text, _words in llm.summarize_calls]
    assert scenario.branch.question not in summarized
    assert len(summarized) == len(scenario.turns)


async def test_a_provider_failure_stops_the_scenario(session):
    """A scenario with four answers cannot be compared with one that has
    five, so a failure raises rather than leaving a hole."""
    user = await new_user(session)

    with pytest.raises(FakeLLMError):
        await run_scenario(
            session, FakeLLMClient(fail_after_chunk=1), user, by_id("dinner-for-twelve")
        )


async def test_every_arm_is_asked_at_once(session):
    """The gate holds every answer until it opens. Asked one after another,
    the first answer would wait at the gate forever and the second would
    never be sent, so seeing all five waiting together proves they overlap."""
    user = await new_user(session)
    gate = asyncio.Event()
    llm = FakeLLMClient(gate=gate)

    task = asyncio.create_task(run_scenario(session, llm, user, by_id("dinner-for-twelve")))

    async def all_waiting():
        while len(llm.calls) < len(STRATEGIES):
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(all_waiting(), timeout=10)
    finally:
        gate.set()

    run = await task
    assert [arm.strategy for arm in run.arms] == list(STRATEGIES)


@pytest.mark.parametrize("scenario", ALL, ids=[scenario.id for scenario in ALL])
async def test_every_scenario_runs(session, scenario):
    user = await new_user(session)

    run = await run_scenario(session, FakeLLMClient(), user, scenario)

    assert len(run.arms) == 5
    assert all(arm.answer for arm in run.arms)
