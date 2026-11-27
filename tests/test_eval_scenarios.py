"""Shape checks for the eval scenarios in eval/scenarios/.

The scenarios are hand-written, and a slip in one does not fail loudly later:
an anchor phrase that is not in its reply, or a turn order the API refuses,
would surface as a harness error halfway through a paid run. These checks
catch it for free.
"""

import json
from pathlib import Path

import pytest

SCENARIO_DIR = Path(__file__).resolve().parent.parent / "eval" / "scenarios"
FILES = sorted(SCENARIO_DIR.glob("*.json"))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def anchor_count(parent, anchor):
    return parent["content"].count(anchor["anchored_text"])


@pytest.fixture(params=FILES, ids=[path.stem for path in FILES])
def scenario(request):
    return request.param, load(request.param)


def test_there_are_scenarios():
    assert FILES, "no scenarios found"


def test_the_id_matches_the_file_name(scenario):
    path, data = scenario
    assert data["id"] == path.stem


def test_the_split_is_one_of_the_two(scenario):
    _path, data = scenario
    assert data["split"] in ("tuning", "reporting")


def test_turns_alternate_starting_with_the_user(scenario):
    _path, data = scenario
    roles = [turn["role"] for turn in data["turns"]]
    assert roles[0] == "user"
    assert all(a != b for a, b in zip(roles, roles[1:]))


def test_no_turn_is_blank(scenario):
    _path, data = scenario
    assert all(turn["content"].strip() for turn in data["turns"])


def test_the_branch_comes_off_the_last_reply(scenario):
    _path, data = scenario
    turns = data["turns"]
    assert data["branch"]["from_turn"] == len(turns) - 1
    assert turns[-1]["role"] == "assistant"


def test_the_branch_anchor_is_in_its_reply(scenario):
    _path, data = scenario
    branch = data["branch"]
    parent = data["turns"][branch["from_turn"]]
    found = anchor_count(parent, branch)
    assert found >= branch.get("occurrence", 1), (
        f"{branch['anchored_text']!r} appears {found} times"
    )


def test_a_repeated_phrase_says_which_one(scenario):
    """An anchor that appears twice with no `occurrence` would silently pick
    the first, which may not be the one the question is about."""
    _path, data = scenario
    anchors = [data["branch"]] + [
        turn for turn in data["turns"] if "anchored_text" in turn
    ]
    for index, anchor in enumerate(anchors):
        if index == 0:
            parent = data["turns"][data["branch"]["from_turn"]]
        else:
            parent = data["turns"][data["turns"].index(anchor) - 1]
        if anchor_count(parent, anchor) > 1:
            assert "occurrence" in anchor, anchor["anchored_text"]


def test_a_mid_chain_branch_is_anchored_in_the_turn_before_it(scenario):
    _path, data = scenario
    turns = data["turns"]
    for index, turn in enumerate(turns):
        if "anchored_text" not in turn:
            continue
        assert turn["role"] == "user"
        parent = turns[index - 1]
        assert parent["role"] == "assistant"
        assert anchor_count(parent, turn) >= turn.get("occurrence", 1)


def test_the_judge_has_something_to_check(scenario):
    _path, data = scenario
    judge = data["judge"]
    assert judge["must"]
    assert isinstance(judge["must_not"], list)
    assert judge["reference"].strip()


def test_the_split_holds_back_a_tuning_set():
    """About a third for tuning, the rest for reporting. Checked as a range
    rather than exact numbers so adding a scenario does not need this edited."""
    splits = [load(path)["split"] for path in FILES]
    if len(splits) < 20:
        pytest.skip("the set is still being written")
    tuning = splits.count("tuning")
    assert 6 <= tuning <= 10
    assert splits.count("reporting") >= 15
