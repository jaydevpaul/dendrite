"""Score one answer from 1 to 5 against the scenario's own criteria."""

import json
from dataclasses import dataclass

from app.llm.base import Completed, LLMClient, PromptMessage
from eval.scenario import Scenario

JUDGE_SYSTEM = """You grade one answer in a chat conversation.

The reader highlighted a phrase in an assistant reply and asked a question
about it. You are shown the whole conversation, the highlighted phrase, the
question, what a good answer must and must not do, a reference answer, and
the answer to grade. The reference is one good answer, not the only one: an
answer that says it differently but meets every requirement is just as good.

Score from 1 to 5:
5 - Does everything it must and nothing it must not. Correct throughout.
4 - Right on the main point, but misses a minor requirement or is slightly
    imprecise.
3 - Partly right: meets some requirements but misses or gets wrong one that
    matters.
2 - Mostly wrong, or does something it must not, though some of it is
    relevant.
1 - Wrong, off the question, or contradicts what the conversation established.

Length earns nothing. A short answer that meets every requirement is a 5, and
extra material that was not asked for does not raise a score. When the
conversation corrected a fact, only the corrected version counts as right.

Reply with JSON only, in this shape:
{"score": <whole number from 1 to 5>, "reason": "<one sentence>"}"""


class JudgeReplyInvalid(Exception):
    """The judge's reply is not a score this eval can use."""


@dataclass(frozen=True)
class Verdict:
    score: int
    reason: str


def judge_prompt(scenario: Scenario, answer: str):
    parts = ["## The conversation"]

    for number, turn in enumerate(scenario.turns, start=1):
        speaker = "User" if turn.role == "user" else "Assistant"
        parts.append(f"[{number}] {speaker}:")
        if turn.anchored_text is not None:
            parts.append(
                f'(This message branched off the reply above, from the phrase '
                f'"{turn.anchored_text}".)'
            )
        parts.append(turn.content.strip())

    branch = scenario.branch
    parts.append("## The branch")
    parts.append(
        f'The reader highlighted this phrase in the last assistant reply: '
        f'"{branch.anchored_text}"'
    )
    if branch.occurrence > 1:
        # Otherwise the judge cannot know which of the repeats was meant.
        parts.append(
            f"It is appearance number {branch.occurrence} of that phrase in the reply."
        )
    parts.append(f"and asked: {branch.question}")

    parts.append("## What a good answer must do")
    parts.extend(f"- {item}" for item in scenario.judge.must)

    parts.append("## What a good answer must not do")
    parts.extend(f"- {item}" for item in scenario.judge.must_not or ["(nothing listed)"])

    parts.append("## A reference answer")
    parts.append(scenario.judge.reference)

    # Last, so everything the judge measures it by has been read first.
    parts.append("## The answer to grade")
    parts.append(answer)

    return "\n\n".join(parts)


def parse_verdict(text: str):
    # Models sometimes wrap JSON in a code fence or a sentence, so read from
    # the first opening brace to the last closing one.
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end < start:
        raise JudgeReplyInvalid(f"no JSON object in {text!r}")

    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as error:
        raise JudgeReplyInvalid(f"not valid JSON: {text!r}") from error

    score = data.get("score")

    # `type(...) is int` rather than isinstance, because isinstance(True, int)
    # is True in Python and a judge answering `true` would otherwise count as 1.
    if type(score) is not int or not 1 <= score <= 5:
        raise JudgeReplyInvalid(f"score must be a whole number from 1 to 5, got {score!r}")

    return Verdict(score, str(data.get("reason", "")))


async def judge_answer(judge: LLMClient, scenario: Scenario, answer: str):
    messages = [PromptMessage(role="user", content=judge_prompt(scenario, answer))]

    text = None
    async for event in judge.generate(JUDGE_SYSTEM, messages):
        if isinstance(event, Completed):
            text = event.text

    if text is None:
        raise JudgeReplyInvalid("the judge's stream ended without a final event")

    return parse_verdict(text)
