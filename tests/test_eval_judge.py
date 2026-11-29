"""The eval judge: one answer in, a score from 1 to 5 out.

The fake client stands in for the judge model, so these check the prompt the
judge is shown and how its reply is read - not whether its scores are any good,
which only a real run can show.
"""

import pytest

from app.context.compose import STRATEGIES
from app.llm.fake import FakeLLMClient
from eval.judge import (
    JUDGE_SYSTEM,
    JudgeReplyInvalid,
    Verdict,
    judge_answer,
    judge_prompt,
    parse_verdict,
)
from eval.scenario import load_scenarios

ALL = load_scenarios()
ANSWER = "Twelve guests means three of the four-litre pots."


def by_id(scenario_id):
    return next(scenario for scenario in ALL if scenario.id == scenario_id)


# --- reading the judge's reply ---------------------------------------------------


def test_a_plain_json_reply():
    assert parse_verdict('{"score": 4, "reason": "close"}') == Verdict(4, "close")


def test_a_reply_wrapped_in_a_code_fence():
    text = '```json\n{"score": 5, "reason": "all there"}\n```'
    assert parse_verdict(text) == Verdict(5, "all there")


def test_a_reply_with_words_around_the_json():
    text = 'Here is my verdict:\n{"score": 2, "reason": "used the old date"}\nThanks.'
    assert parse_verdict(text).score == 2


@pytest.mark.parametrize("score", [0, 6, -1])
def test_a_score_off_the_scale_is_refused(score):
    with pytest.raises(JudgeReplyInvalid):
        parse_verdict(f'{{"score": {score}, "reason": "x"}}')


@pytest.mark.parametrize("score", ["4.5", '"4"', "true", "null"])
def test_a_score_that_is_not_a_whole_number_is_refused(score):
    """Half points would quietly change the scale the margin was set on."""
    with pytest.raises(JudgeReplyInvalid):
        parse_verdict(f'{{"score": {score}, "reason": "x"}}')


@pytest.mark.parametrize(
    "text",
    ["", "four out of five", '{"reason": "no score"}', '{"score": 4', "[4]"],
)
def test_a_reply_that_is_not_a_verdict_is_refused(text):
    with pytest.raises(JudgeReplyInvalid):
        parse_verdict(text)


def test_a_missing_reason_is_allowed():
    assert parse_verdict('{"score": 3}') == Verdict(3, "")


# --- what the judge is shown -----------------------------------------------------


def test_the_judge_sees_the_whole_conversation():
    """Without the early turns it cannot tell a revised fact from the
    original, which is exactly what several scenarios test."""
    scenario = by_id("trip-budget-revised")
    prompt = judge_prompt(scenario, ANSWER)

    for turn in scenario.turns:
        assert turn.content.strip() in prompt


def test_the_judge_sees_the_branch_and_the_criteria():
    scenario = by_id("dinner-for-twelve")
    prompt = judge_prompt(scenario, ANSWER)

    assert scenario.branch.anchored_text in prompt
    assert scenario.branch.question in prompt
    assert scenario.judge.reference in prompt
    for item in scenario.judge.must + scenario.judge.must_not:
        assert item in prompt
    assert ANSWER in prompt


def test_the_judge_is_not_told_which_strategy_answered():
    """A judge that knows it is grading the cheap arm can be lenient or harsh
    on it; scoring blind is what makes the arms comparable."""
    for scenario in ALL:
        prompt = JUDGE_SYSTEM + judge_prompt(scenario, ANSWER)
        for name in STRATEGIES:
            assert name not in prompt


def test_the_answer_comes_last():
    """Everything the judge needs to know is read before the thing it grades."""
    scenario = by_id("dinner-for-twelve")
    prompt = judge_prompt(scenario, ANSWER)

    assert prompt.rstrip().endswith(ANSWER)
    assert prompt.index(scenario.judge.reference) < prompt.index(ANSWER)


def test_the_rubric_says_length_earns_nothing():
    """The span-only scenarios exist to catch a judge that rewards length."""
    assert "length" in JUDGE_SYSTEM.lower()


# --- asking the judge ------------------------------------------------------------


async def test_the_judge_is_asked_once_with_the_rubric():
    scenario = by_id("dinner-for-twelve")
    judge = FakeLLMClient(chunks=['{"score": 4, ', '"reason": "fine"}'])

    verdict = await judge_answer(judge, scenario, ANSWER)

    assert verdict == Verdict(4, "fine")
    assert len(judge.calls) == 1
    call = judge.calls[0]
    assert call.system == JUDGE_SYSTEM
    assert [message.role for message in call.messages] == ["user"]
    assert call.messages[0].content == judge_prompt(scenario, ANSWER)


async def test_an_unreadable_verdict_raises():
    judge = FakeLLMClient(chunks=["I would say it is pretty good."])

    with pytest.raises(JudgeReplyInvalid):
        await judge_answer(judge, by_id("dinner-for-twelve"), ANSWER)
