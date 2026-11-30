"""Context composition - the types, and the interface section 5 locks.

Five implementations sit behind `ContextStrategy`: section 5's arms 1-3 in
`strategies.py`, the two decay arms in C3-C5. Section 7 compares them against
each other, so everything the arms *share* lives here and is written exactly
once. A difference in how two arms render the same question would show up in
the eval as a quality difference that has nothing to do with context
composition.
"""

import re
from uuid import UUID

from dataclasses import dataclass,field
from app.llm.base import LLMClient, PromptMessage, PromptRole
from collections.abc import Sequence,Mapping

from typing import Any,Protocol,cast,Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.models._shared import AnyStrategy
from app.models.edge import Edge
from app.models.message import Message
from app.services.ancestors import AncestorWalk, AncestorStep


SYSTEM_PROMPT = (
    "You are answering inside a branching conversation. The turns before the "
    "final question are its ancestors, oldest first, and may be an incomplete "
    "record of the conversation. A turn whose content begins with [summarised] "
    "is a summary of what that participant said, not their own words. If the "
    "final question quotes a highlighted passage, that passage is what the user "
    "is asking about. Answer the final question."
)

WALK_TRUNCATED = "walk_truncated"


SUMMARY_MISSING = "summary_missing"
SUMMARY_MARKER = "[summarised]"
EMBEDDING_MISSING="embedding_missing"


# prepended when the oldest verbatim turn is an assistant turn, since
# messages[0] must be a user message on every current provider.
EARLIER_PLACEHOLDER = PromptMessage(
    role="user", content="(earlier in the conversation)"
)


# How much of the reply to show on each side of a highlight. A phrase can
# appear more than once in a reply, and the words alone do not say which one
# the user picked - only where it sits does.
SURROUNDING_CHARS = 200
HIGHLIGHT_OPEN = "[["
HIGHLIGHT_CLOSE = "]]"


def highlight_in_place(source: str, start: int, end: int, text: str):
    """The highlight with the text around it, the highlight itself marked.

    None if the reply no longer holds the highlighted words at those offsets:
    marking the wrong words would be worse than marking none.
    """

    if source[start:end] != text:
        return None

    lead = max(0, start - SURROUNDING_CHARS)
    tail = min(len(source), end + SURROUNDING_CHARS)
    before = source[lead:start]
    after = source[end:tail]

    # A cut can land mid-word, so drop the broken word and show the cut.
    if lead > 0:
        before = "…" + re.sub(r"^\S*\s*", "", before, count=1)
    if tail < len(source):
        after = re.sub(r"\s*\S*$", "", after, count=1) + "…"

    return f"{before}{HIGHLIGHT_OPEN}{text}{HIGHLIGHT_CLOSE}{after}"


@dataclass(frozen=True)
class Anchor:
    """The highlighted span a branch was created from."""

    start: int
    end: int
    text: str
    # The highlight inside the reply around it. None when it cannot be placed.
    passage: str | None = None

    @classmethod
    def from_edge(cls, edge: Edge, parent: Message):

        if edge.anchor_start is None:
            return None

        start = edge.anchor_start
        end = cast(int, edge.anchor_end)
        text = cast(str, edge.anchored_text)

        return cls(
            start=start,
            end=end,
            text=text,
            passage=highlight_in_place(parent.content, start, end, text),
        )


def anchor_from_walk(walk: AncestorWalk):
    if not walk.steps:
        return None

    # steps[0] is the reply the highlight was taken from, and its edge is the
    # one holding the anchor.
    return Anchor.from_edge(walk.steps[0].edge, walk.steps[0].message)


@dataclass(frozen=True)
class StrategyRequest:
    session: AsyncSession
    llm: LLMClient
    question: Message
    anchor: Anchor | None
    walk: AncestorWalk


@dataclass(frozen=True)
class ComposedContext:
    """The result of composition."""

    system: str
    messages: list[PromptMessage]
    strategy_used: AnyStrategy
    degradations: list[str] = field(default_factory=list)

    def as_payload(self):

        return {
            "system":self.system,
            "messages":[
                {"role":message.role, "content":message.content}
                for message in self.messages
            ]
        }

# There is no "drop" level on purpose. Older ancestors get shorter, never
# removed, so decay and full inheritance cover exactly the same ancestors and
# differ only in how much of each one is sent. That is what lets a token saving
# be credited to summarizing rather than to having quietly sent less.
Fidelity = Literal["full", "summary"]


class DecayFunction(Protocol):
    """How fidelity falls off as ancestors get older"""

    def assign(self, steps: Sequence[AncestorStep]) -> list[Fidelity]: ...

class ContextStrategy(Protocol):
    """The swappable interface. A strategy names itself rather than being
    labelled by its caller, so that when one falls back to a simpler strategy,
    what gets recorded is what actually ran and not what was asked for."""
    name: AnyStrategy

    async def compose(self,request: StrategyRequest): ...


def full_turn(message: Message):

    return PromptMessage(
        role=cast(PromptRole,message.role),
        content=message.content
    )


def summarised_turn(message:Message, summary_text:str):
    """A summarized ancestor"""

    return PromptMessage(
        role=cast(PromptRole,message.role),
        content=f"{SUMMARY_MARKER} {summary_text}"
    )    




def render_question(question: Message, anchor: Anchor|None):

    if anchor is None:
        return PromptMessage(role="user",content=question.content)

    if anchor.passage is None:
        highlight = (
            "Highlighted from the previous message:\n"
            '"""\n'
            f"{anchor.text}\n"
            '"""\n\n'
        )
    else:
        highlight = (
            "Highlighted from the previous message, marked "
            f"{HIGHLIGHT_OPEN}like this{HIGHLIGHT_CLOSE} where it sits:\n"
            '"""\n'
            f"{anchor.passage}\n"
            '"""\n\n'
        )

    return PromptMessage(role="user", content=highlight + question.content)


def ensure_leading_user_turn(messages: list[PromptMessage]) -> list[PromptMessage]:
    if messages and messages[0].role == "assistant":
        return [EARLIER_PLACEHOLDER, *messages]

    return messages

def retrieval_query_text(question: Message, anchor: Anchor | None):
    """The text retrieval searches with: the question, plus the highlight.
    The question alone is usually too short to match anything on.
    """

    if anchor is None:
        return question.content

    return f"{question.content}\n\n{anchor.text}"

def summarised_ids(steps: Sequence[AncestorStep], fidelities:Sequence[Fidelity]):
    """The ids of the levels marked for summarizing, in walk order."""

    return [
        step.message.id
        for step,fidelity in zip(steps,fidelities)
        if fidelity =="summary"
        
    ]

def render_decayed(
        request:StrategyRequest,
        fidelities:Sequence[Fidelity],
        summaries: Mapping[UUID,str],
        name: AnyStrategy,
        extra: Sequence[str]=()
):
    messages = []
    summary_missing= False


    for step,fidelity in zip(reversed(request.walk.steps),reversed(fidelities)):
        summary_text = (
            summaries.get(step.message.id) if fidelity == "summary" else None
        )

        if fidelity =="summary" and summary_text is None:
            summary_missing =True

        messages.append(
            full_turn(step.message)
            if summary_text is None
            else summarised_turn(step.message,summary_text)
        )

    messages.append(render_question(request.question,request.anchor))

    degradations = []

    if request.walk.truncated:
        degradations.append(WALK_TRUNCATED)

    if summary_missing:
        degradations.append(SUMMARY_MISSING)

    degradations.extend(extra)


    return ComposedContext(
        system=SYSTEM_PROMPT,
        messages=ensure_leading_user_turn(messages),
        strategy_used=name,
        degradations=degradations
    )






































