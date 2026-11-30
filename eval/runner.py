"""Ask every strategy the same branch question, and keep what each answered."""


import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.context.base import ComposedContext, ContextStrategy
from app.context.compose import STRATEGIES, prepare_request
from app.llm.base import Completed, LLMClient
from app.models.conversation import Conversation
from app.models.user import User
from app.services.embedding import embed_message
from app.services.summary import summarize_message
from eval.loader import load_scenario
from eval.scenario import Scenario


@dataclass(frozen=True)
class ArmAnswer:
    strategy: str
    answer: str
    # As the provider reported them, which is what gets billed.
    input_tokens: int | None
    output_tokens: int | None
    model: str
    # Anything the strategy had to fall back on, such as a missing summary.
    degradations: list[str]




@dataclass(frozen=True)
class ScenarioRun:
    scenario_id: str
    split: str
    arms: list[ArmAnswer]



async def run_scenario(
        session: AsyncSession, llm:LLMClient, user:User, scenario: Scenario,
        strategies: Mapping[str, ContextStrategy] = STRATEGIES,
):
    loaded = await load_scenario(session,user,scenario)

    conversation = await session.get(Conversation,loaded.conversation_id)

    request, _resolution =await prepare_request(
        session,conversation,loaded.question_id,llm
    )


    for step in request.walk.steps:
        await summarize_message(session,llm,step.message.id)
        await embed_message(session,llm,step.message.id)

    # Composing reads the database through the one session, and a session
    # cannot run two queries at once, so the prompts are built one by one.
    contexts = {}
    for name,strategy in strategies.items():
        contexts[name] = await strategy.compose(request)

    # Asking the model touches no database, so every arm is asked at the same
    # time. Five answers then take as long as the slowest one, not all five
    # added up. gather hands the results back in the order it was given them.
    answers = await asyncio.gather(
        *(_answer(llm,context) for context in contexts.values())
    )

    arms=[]
    for (name,context),completed in zip(contexts.items(),answers):
        arms.append(
            ArmAnswer(
                strategy=name,
                answer=completed.text,
                input_tokens=completed.input_tokens,
                output_tokens=completed.output_tokens,
                model=completed.model,
                degradations=list(context.degradations)
            )
        )

    return ScenarioRun(scenario.id,scenario.split,arms)





async def _answer(llm:LLMClient,context:ComposedContext):
    """Read the whole stream and keep only its last event, which carries the
    full text and the token counts."""

    completed = None

    async for event in llm.generate(context.system, context.messages):
        if isinstance(event,Completed):
            completed=event

    if completed is None:
        raise RuntimeError("the stream ended without a final event")


    return completed
