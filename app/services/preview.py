"""Every strategy's context for one message, built without generating.

The strategy picker shows the same question composed five ways, with a size
beside each, so a strategy can be chosen by looking rather than guessing.
Nothing is written.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.context.base import ComposedContext
from app.context.compose import STRATEGIES, prepare_request
from app.context.strategies import SpanOnlyRequiresAnchor
from app.context.tokens import estimate_tokens
from app.llm.base import LLMClient
from app.models._shared import ALL_STRATEGIES, AnyStrategy
from app.models.conversation import Conversation
from app.services.ancestors import StrategyResolution
from app.services.generation import NotAUserMessage


@dataclass(frozen=True)
class ArmPreview:
    strategy: AnyStrategy
    context: ComposedContext | None  # None when this strategy cannot run here
    estimated_tokens: int | None


@dataclass(frozen=True)
class ContextPreview:
    resolution: StrategyResolution
    arms: list[ArmPreview]


async def preview_contexts(
    session: AsyncSession,
    conversation: Conversation,
    message_id: UUID,
    llm: LLMClient,
):
    request, resolution = await prepare_request(session, conversation, message_id, llm)

    if request.question.role != "user":
        raise NotAUserMessage(message_id)

    arms = []

    # One after another, never with asyncio.gather: all five share one
    # database session, and a session cannot run two queries at once.
    for name in ALL_STRATEGIES:
        try:
            context = await STRATEGIES[name].compose(request)
        except SpanOnlyRequiresAnchor:
            # A continuation has no highlighted span, so SpanOnly has nothing
            # to send. The other four still compose.
            arms.append(ArmPreview(name, None, None))
            continue

        arms.append(ArmPreview(name, context, estimate_tokens(context)))

    return ContextPreview(resolution, arms)
