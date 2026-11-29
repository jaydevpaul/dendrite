"""Write one scenario into the database as a real conversation.

Every message goes through create_message, the same function the API uses,
so the eval composes from exactly the shape a reader's own branch has, and a
scenario the app would refuse is refused here too.
"""


from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.models.message import Message
from app.models.user import User
from app.schemas.message import MessageCreate
from app.services.conversation import create_conversation
from app.services.message import create_message
from eval.scenario import Scenario



class AnchorNotFound(Exception):
    """The highlighted phrase is not in the reply it is supposed to be in."""


def anchor_offsets(text: str, phrase: str, occurrence: int = 1):
    """Start and end of the nth appearance of `phrase` in `text`."""

    start = -1

    for _ in range(occurrence):
        start = text.find(phrase, start + 1)
        if start == -1:
            raise AnchorNotFound(f"{phrase!r} does not appear {occurrence} times")

    return start, start + len(phrase)


@dataclass(frozen=True)
class LoadedScenario:
    scenario: Scenario
    conversation_id: UUID
    # The branch question at the end, which every strategy is asked to answer.
    question_id: UUID






async def load_scenario(session: AsyncSession, user: User, scenario: Scenario):
    # The default strategy does not matter: the runner composes with each of
    # the five directly rather than letting the conversation choose.
    conversation = await create_conversation(
        session, user, title=f"eval: {scenario.id}", default_strategy="FullInheritance"
    )

    parent = None

    for turn in scenario.turns:
        parent = await _write(
            session,
            conversation,
            parent,
            turn.role,
            turn.content,
            turn.anchored_text,
            turn.occurrence,
        )

    question = await _write(
        session,
        conversation,
        parent,
        "user",
        scenario.branch.question,
        scenario.branch.anchored_text,
        scenario.branch.occurrence,
    )

    return LoadedScenario(scenario, conversation.id, question.id)


async def _write(
    session: AsyncSession,
    conversation: Conversation,
    parent: Message | None,
    role: str,
    content: str,
    anchored_text: str | None,
    occurrence: int,
):
    body = {
        "role": role,
        "content": content,
        "parent_message_id": parent.id if parent is not None else None,
    }

    if anchored_text is not None:
        # Counted against the reply as stored, not as written in the file:
        # the API strips spaces off the ends of a message, which would shift
        # every offset counted in the file.
        start, end = anchor_offsets(parent.content, anchored_text, occurrence)
        body.update(anchor_start=start, anchor_end=end, anchored_text=anchored_text)

    message, _edge = await create_message(session, conversation, MessageCreate(**body))
    # Writing the first message makes create_message discard its copy of the
    # conversation, and touching it after that crashes, so read it back now.
    await session.refresh(conversation)

    return message
