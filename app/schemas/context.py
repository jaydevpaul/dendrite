from pydantic import BaseModel, ConfigDict

from app.llm.base import PromptRole
from app.models._shared import AnyStrategy
from app.schemas.ancestors import StrategyResolutionOut


class PromptMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    role: PromptRole
    content: str


class ComposedContextOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    system: str
    messages: list[PromptMessageOut]
    # Can differ from the strategy asked for: retrieval falls back to plain
    # decay when the embedder does not answer.
    strategy_used: AnyStrategy
    degradations: list[str]


class ArmPreviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    strategy: AnyStrategy
    context: ComposedContextOut | None
    estimated_tokens: int | None


class ContextPreviewOut(BaseModel):
    """GET .../contexts: what each strategy would send, and which one will."""

    model_config = ConfigDict(from_attributes=True)

    resolution: StrategyResolutionOut
    arms: list[ArmPreviewOut]
