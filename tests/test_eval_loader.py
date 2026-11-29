"""The eval loader: a scenario file in, a real conversation out.

The loader writes through the same `create_message` the API uses, so a
scenario the app would refuse is refused here too, and the eval composes from
exactly the shape a reader's own branch has.
"""

import pytest
from sqlalchemy import select

from app.context.compose import prepare_request
from eval.loader import AnchorNotFound, anchor_offsets, load_scenario
from eval.scenario import Scenario, load_scenarios
from app.llm.fake import FakeLLMClient
from app.models.conversation import Conversation
from app.models.edge import Edge
from app.models.message import Message
from tests.graph_builders import new_user

ALL = load_scenarios()


def by_id(scenario_id):
    return next(scenario for scenario in ALL if scenario.id == scenario_id)


async def edges_of(session, conversation_id):
    result = await session.execute(
        select(Edge)
        .join(Message, Edge.child_message_id == Message.id)
        .where(Message.conversation_id == conversation_id)
    )
    return result.scalars().all()


async def message(session, message_id):
    return await session.get(Message, message_id)


# --- finding the anchor ------------------------------------------------------


def test_the_first_occurrence_by_default():
    assert anchor_offsets("a cat and a cat", "cat") == (2, 5)


def test_a_later_occurrence_when_asked():
    assert anchor_offsets("a cat and a cat", "cat", occurrence=2) == (12, 15)


def test_a_missing_phrase_raises():
    with pytest.raises(AnchorNotFound):
        anchor_offsets("a cat", "dog")


def test_asking_for_more_occurrences_than_there_are_raises():
    with pytest.raises(AnchorNotFound):
        anchor_offsets("a cat", "cat", occurrence=2)


# --- reading the files -------------------------------------------------------


def test_every_file_is_read():
    assert len(ALL) == 25
    assert all(isinstance(scenario, Scenario) for scenario in ALL)


def test_a_split_can_be_read_on_its_own():
    assert len(load_scenarios("tuning")) == 8
    assert len(load_scenarios("reporting")) == 17


# --- writing a conversation ----------------------------------------------------


async def test_a_scenario_becomes_a_conversation_ending_in_a_branch(session):
    user = await new_user(session)
    scenario = by_id("dinner-for-twelve")

    loaded = await load_scenario(session, user, scenario)

    conversation = await session.get(Conversation, loaded.conversation_id)
    assert conversation.user_id == user.id

    question = await message(session, loaded.question_id)
    assert question.role == "user"
    assert question.content == scenario.branch.question

    edges = await edges_of(session, loaded.conversation_id)
    # Six turns and the question: six links, one of them the branch.
    assert len(edges) == len(scenario.turns)
    branches = [edge for edge in edges if edge.anchored_text is not None]
    assert len(branches) == 1
    assert branches[0].child_message_id == question.id


async def test_the_offsets_point_at_the_phrase_in_the_stored_reply(session):
    user = await new_user(session)
    scenario = by_id("dinner-for-twelve")

    loaded = await load_scenario(session, user, scenario)

    edges = await edges_of(session, loaded.conversation_id)
    branch = next(edge for edge in edges if edge.anchored_text is not None)
    parent = await message(session, branch.parent_message_id)
    assert parent.content[branch.anchor_start : branch.anchor_end] == (
        scenario.branch.anchored_text
    )


async def test_a_repeated_phrase_anchors_the_occurrence_named(session):
    user = await new_user(session)
    scenario = by_id("repeated-phrase-two-lists")
    assert scenario.branch.occurrence == 2

    loaded = await load_scenario(session, user, scenario)

    edges = await edges_of(session, loaded.conversation_id)
    branch = next(edge for edge in edges if edge.child_message_id == loaded.question_id)
    parent = await message(session, branch.parent_message_id)
    first = parent.content.find(scenario.branch.anchored_text)
    assert branch.anchor_start > first


async def test_a_branch_inside_the_chain_is_written_as_a_branch(session):
    user = await new_user(session)
    scenario = by_id("nested-branch-essay")
    mid_chain = [turn for turn in scenario.turns if turn.anchored_text is not None]
    assert mid_chain

    loaded = await load_scenario(session, user, scenario)

    edges = await edges_of(session, loaded.conversation_id)
    anchored = [edge for edge in edges if edge.anchored_text is not None]
    assert len(anchored) == len(mid_chain) + 1


async def test_the_question_composes_like_a_readers_own_branch(session):
    """The whole point of loading through the API's write path: the walk from
    the question reaches every turn, and the anchor comes back off the edge."""
    user = await new_user(session)
    scenario = by_id("dinner-for-twelve")
    loaded = await load_scenario(session, user, scenario)
    conversation = await session.get(Conversation, loaded.conversation_id)

    request, resolution = await prepare_request(
        session, conversation, loaded.question_id, FakeLLMClient()
    )

    assert len(request.walk.steps) == len(scenario.turns)
    assert request.anchor.text == scenario.branch.anchored_text
    assert resolution.strategy == "SpanOnly"


@pytest.mark.parametrize("scenario", ALL, ids=[scenario.id for scenario in ALL])
async def test_every_scenario_loads(session, scenario):
    """A scenario the API would refuse fails here, before a paid run does."""
    user = await new_user(session)
    loaded = await load_scenario(session, user, scenario)
    assert await message(session, loaded.question_id) is not None
