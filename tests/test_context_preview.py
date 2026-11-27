"""The strategy picker's backend: every strategy's context for one message,
composed without generating anything.

Service tests build graph shapes directly; route tests go through HTTP for what
only a route can get wrong - ownership, the status codes, and serialization.
"""

from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.context.base import ComposedContext, SYSTEM_PROMPT
from app.context.tokens import estimate_tokens
from app.llm.base import PromptMessage
from app.llm.fake import FakeLLMClient
from app.models._shared import ALL_STRATEGIES
from app.models.generation import Generation
from app.models.message import Message
from app.services.ancestors import MessageNotFound
from app.services.generation import NotAUserMessage
from app.services.preview import preview_contexts
from tests.graph_builders import a_deep_question, a_question


async def preview(session, conversation, message_id):
    return await preview_contexts(session, conversation, message_id, FakeLLMClient())


def by_name(result):
    return {arm.strategy: arm for arm in result.arms}


# --- the token estimate -----------------------------------------------------


def a_context(*contents):
    return ComposedContext(
        system=SYSTEM_PROMPT,
        messages=[PromptMessage(role="user", content=text) for text in contents],
        strategy_used="ParentOnly",
    )


def test_more_text_estimates_more_tokens():
    short = estimate_tokens(a_context("hello"))
    longer = estimate_tokens(a_context("hello", "and a much longer second turn here"))
    assert 0 < short < longer


def test_the_system_prompt_is_counted():
    """Every arm sends the same system prompt, so leaving it out would make the
    smallest arms look cheaper relative to the rest than they are."""
    assert estimate_tokens(a_context("")) > 0


def test_text_that_looks_like_a_special_token_does_not_raise():
    """tiktoken refuses special-token text by default. A user who pastes it
    into a message would otherwise turn the picker into a 500."""
    assert estimate_tokens(a_context("<|endoftext|> pasted from a log")) > 0


# --- the service ------------------------------------------------------------


async def test_a_branch_question_composes_all_five(session):
    conversation, question, _ = await a_question(session)

    result = await preview(session, conversation, question.id)

    assert [arm.strategy for arm in result.arms] == list(ALL_STRATEGIES)
    for arm in result.arms:
        assert arm.context is not None
        assert arm.estimated_tokens > 0


async def test_the_strategy_that_would_run_comes_back_too(session):
    """A blank branch edge resolves to SpanOnly. The picker highlights it."""
    conversation, question, _ = await a_question(session)

    result = await preview(session, conversation, question.id)

    assert result.resolution.strategy == "SpanOnly"
    assert result.resolution.source == "branch_default"


async def test_span_only_is_unavailable_on_a_continuation(session):
    """A continuation has no span, so there is nothing for SpanOnly to send.
    The other four still compose; the request does not fail over one arm."""
    conversation, question, _ = await a_question(session, anchor=None)

    arms = by_name(await preview(session, conversation, question.id))

    assert arms["SpanOnly"].context is None
    assert arms["SpanOnly"].estimated_tokens is None
    for name in ALL_STRATEGIES:
        if name != "SpanOnly":
            assert arms[name].context is not None


async def test_the_sizes_differ_the_way_the_strategies_do(session):
    """Seven ancestors, the older four summarized: the whole chain at full text
    is the largest, the decayed chain is smaller, one parent is smaller still."""
    conversation, question, ancestors = await a_deep_question(
        session, "FullInheritance"
    )

    # The builder's messages are a few words each, shorter than their own
    # summaries. Give the summarized ones the length a real reply has, or
    # summarizing them would cost tokens instead of saving them.
    for ancestor in ancestors[:-3]:
        ancestor.content = "a long explanation of the trade-offs " * 40
    await session.commit()

    arms = by_name(await preview(session, conversation, question.id))
    tokens = {name: arm.estimated_tokens for name, arm in arms.items()}

    assert tokens["FullInheritance"] > tokens["HierarchicalDecay"]
    assert tokens["HierarchicalDecay"] > tokens["ParentOnly"]


async def test_each_estimate_is_of_its_own_context(session):
    conversation, question, _ = await a_deep_question(session, "FullInheritance")

    for arm in (await preview(session, conversation, question.id)).arms:
        if arm.context is not None:  # SpanOnly, on this continuation
            assert arm.estimated_tokens == estimate_tokens(arm.context)


async def test_an_assistant_message_has_nothing_to_preview(session):
    conversation, _question, ancestors = await a_question(session)

    with pytest.raises(NotAUserMessage):
        await preview(session, conversation, ancestors[-1].id)


async def test_an_unknown_message_is_not_found(session):
    conversation, _question, _ = await a_question(session)

    with pytest.raises(MessageNotFound):
        await preview(session, conversation, uuid4())


async def test_nothing_is_written(session):
    """A preview must never leave a blank reply or a Generation row behind -
    either would show up in the thread or in the eval's token sums."""
    conversation, question, _ = await a_question(session)
    messages = await session.scalar(select(func.count()).select_from(Message))
    generations = await session.scalar(select(func.count()).select_from(Generation))

    await preview(session, conversation, question.id)

    assert await session.scalar(select(func.count()).select_from(Message)) == messages
    assert (
        await session.scalar(select(func.count()).select_from(Generation))
        == generations
    )


# --- the route --------------------------------------------------------------

ALICE = ("alice@example.com", "a-good-password")
BOB = ("bob@example.com", "another-password")


async def signup(client, who):
    email, password = who
    await client.post("/auth/signup", json={"email": email, "password": password})


async def seeded(client):
    """root question -> assistant reply -> follow-up question."""
    await signup(client, ALICE)
    conversation_id = (await client.post("/conversations", json={})).json()["id"]

    async def post(**body):
        response = await client.post(
            f"/conversations/{conversation_id}/messages", json=body
        )
        return response.json()["message"]

    root = await post(role="user", content="explain HNSW")
    reply = await post(
        role="assistant",
        content="HNSW trades recall for speed.",
        parent_message_id=root["id"],
    )
    follow = await post(
        role="user", content="and the cost?", parent_message_id=reply["id"]
    )
    return conversation_id, reply, follow


def contexts_url(conversation_id, message_id):
    return f"/conversations/{conversation_id}/messages/{message_id}/contexts"


async def test_the_route_returns_every_arm(client):
    conversation_id, _reply, follow = await seeded(client)

    response = await client.get(contexts_url(conversation_id, follow["id"]))
    assert response.status_code == 200

    body = response.json()
    assert body["resolution"]["strategy"] == "HierarchicalDecayWithRetrieval"
    assert body["resolution"]["source"] == "conversation_default"
    assert [arm["strategy"] for arm in body["arms"]] == list(ALL_STRATEGIES)

    arms = {arm["strategy"]: arm for arm in body["arms"]}
    assert arms["SpanOnly"]["context"] is None

    full = arms["FullInheritance"]["context"]
    assert full["system"] == SYSTEM_PROMPT
    assert [turn["content"] for turn in full["messages"]] == [
        "explain HNSW",
        "HNSW trades recall for speed.",
        "and the cost?",
    ]
    assert full["strategy_used"] == "FullInheritance"
    assert full["degradations"] == []
    assert arms["FullInheritance"]["estimated_tokens"] > 0


async def test_the_route_refuses_an_assistant_message(client):
    conversation_id, reply, _follow = await seeded(client)

    response = await client.get(contexts_url(conversation_id, reply["id"]))
    assert response.status_code == 422


async def test_an_unknown_message_is_404(client):
    conversation_id, _reply, _follow = await seeded(client)

    response = await client.get(contexts_url(conversation_id, uuid4()))
    assert response.status_code == 404


async def test_a_strangers_conversation_is_404_not_403(client):
    conversation_id, _reply, follow = await seeded(client)

    await client.post("/auth/logout")
    await signup(client, BOB)

    response = await client.get(contexts_url(conversation_id, follow["id"]))
    assert response.status_code == 404
