"""The tuning sweep: try each setting of the two decay arms on the tuning
scenarios, and pick the cheapest one whose answers held up.

The traps here are silent ones. A strategy built with its arguments in the
wrong slots runs fine at the default settings, so every "setting" would be the
same setting and the sweep would pick noise. A summary length that never
reached the summarizer would do the same. Both are pinned below.
"""

import json

import pytest

from app.context.decay import TieredDecay
from app.context.strategies import (
    FullInheritance,
    HierarchicalDecay,
    HierarchicalDecayWithRetrieval,
)
from app.core.config import settings
from app.llm.fake import FakeLLMClient
from app.services.summary import summary_word_target
from eval.report import BASELINE
from eval.scenario import load_scenarios
from eval.sweep import (
    FULL_DEPTHS,
    MAX_PROMOTIONS,
    SUMMARY_RATIOS,
    Candidate,
    analyze,
    build,
    candidates,
    choose,
    render_sweep,
    run_sweep,
    summary_ratio,
)

ALL = load_scenarios()
TUNING = [scenario for scenario in ALL if scenario.split == "tuning"]
VERDICT = '{"score": 4, "reason": "fine"}'
DECAY = "HierarchicalDecay"
RETRIEVAL = "HierarchicalDecayWithRetrieval"


def by_id(scenario_id):
    return next(scenario for scenario in ALL if scenario.id == scenario_id)


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# --- the grid ----------------------------------------------------------------------


def test_every_depth_for_decay_and_every_depth_and_cap_for_retrieval():
    grid = candidates()

    decay = [c for c in grid if c.arm == DECAY]
    retrieval = [c for c in grid if c.arm == RETRIEVAL]
    assert {c.full_depth for c in decay} == set(FULL_DEPTHS)
    assert len(decay) == len(FULL_DEPTHS)
    assert len(retrieval) == len(FULL_DEPTHS) * len(MAX_PROMOTIONS)
    assert len({c.label for c in grid}) == len(grid)


def test_a_decay_candidate_is_built_with_its_depth():
    strategy = build(Candidate(DECAY, full_depth=1, max_promotions=None))

    assert isinstance(strategy, HierarchicalDecay)
    assert strategy.decay == TieredDecay(full_depth=1)
    assert strategy.name == DECAY


def test_a_retrieval_candidate_is_built_with_its_depth_and_cap():
    """The retrieval strategy's second field is `fraction`, not the cap, so a
    positional call would put the cap in the wrong place and nothing would
    raise."""
    strategy = build(Candidate(RETRIEVAL, full_depth=4, max_promotions=2))

    assert isinstance(strategy, HierarchicalDecayWithRetrieval)
    assert strategy.decay == TieredDecay(full_depth=4)
    assert strategy.max_promotions == 2
    assert strategy.fraction == pytest.approx(1 / 3)
    assert strategy.name == RETRIEVAL


def test_the_baseline_is_built_as_full_inheritance():
    assert isinstance(build(Candidate(BASELINE, None, None)), FullInheritance)


# --- the summary length ------------------------------------------------------------


def test_the_summary_ratio_is_used_inside_and_put_back_after():
    long_text = "word " * 1000
    before = settings.summary_ratio

    with summary_ratio(0.10):
        assert summary_word_target(long_text) == 100

    assert settings.summary_ratio == before


def test_the_summary_ratio_is_put_back_even_after_an_error():
    before = settings.summary_ratio

    with pytest.raises(RuntimeError):
        with summary_ratio(0.25):
            raise RuntimeError("boom")

    assert settings.summary_ratio == before


# --- running it --------------------------------------------------------------------


async def sweep(session_factory, out, scenarios, repeats=1, ratios=SUMMARY_RATIOS, llm=None, judge=None):
    await run_sweep(
        session_factory,
        llm or FakeLLMClient(),
        judge or FakeLLMClient(chunks=[VERDICT]),
        scenarios,
        repeats,
        out,
        ratios=ratios,
    )


async def test_every_candidate_at_every_ratio_and_the_baseline_once(session_factory, tmp_path):
    out = tmp_path / "sweep.jsonl"

    await sweep(session_factory, out, TUNING[:1])

    rows = read_rows(out)
    baseline = [row for row in rows if row["arm"] == BASELINE]
    assert len(baseline) == 1
    assert len(rows) == 1 + len(SUMMARY_RATIOS) * len(candidates())
    settings_seen = {
        (row["arm"], row["full_depth"], row["summary_ratio"], row["max_promotions"])
        for row in rows
        if row["arm"] != BASELINE
    }
    assert len(settings_seen) == len(rows) - 1


async def test_a_shallower_tier_sends_a_smaller_prompt(session_factory, tmp_path):
    """Proof the depth reached the strategy: at depth 1 more of the chain is
    summarized, so the prompt is smaller than at depth 4."""
    out = tmp_path / "sweep.jsonl"

    await sweep(session_factory, out, [by_id("trip-budget-revised")], ratios=(0.15,))

    decay = {row["full_depth"]: row["input_tokens"] for row in read_rows(out) if row["arm"] == DECAY}
    assert decay[1] < decay[4]


async def test_a_larger_ratio_asks_for_longer_summaries(session_factory, tmp_path):
    """Proof the ratio reached the summarizer, not just the results file."""
    scenario = by_id("span-only-long-garden")
    short, long = FakeLLMClient(), FakeLLMClient()

    await sweep(session_factory, tmp_path / "a.jsonl", [scenario], ratios=(0.10,), llm=short)
    await sweep(session_factory, tmp_path / "b.jsonl", [scenario], ratios=(0.25,), llm=long)

    longest = lambda llm: max(words for _text, words in llm.summarize_calls)
    assert longest(short) < longest(long)


async def test_a_second_run_does_not_redo_anything(session_factory, tmp_path):
    out = tmp_path / "sweep.jsonl"
    await sweep(session_factory, out, TUNING[:1], ratios=(0.15,))
    before = read_rows(out)

    judge = FakeLLMClient(chunks=[VERDICT])
    await sweep(session_factory, out, TUNING[:1], ratios=(0.15,), judge=judge)

    assert read_rows(out) == before
    assert judge.calls == []


# --- choosing ----------------------------------------------------------------------


def row(scenario, arm, score, input_tokens, full_depth=None, ratio=None, promotions=None):
    return {
        "scenario_id": scenario,
        "split": "tuning",
        "repeat": 1,
        "arm": arm,
        "strategy": arm,
        "full_depth": full_depth,
        "summary_ratio": ratio,
        "max_promotions": promotions,
        "answer": "a",
        "input_tokens": input_tokens,
        "output_tokens": 10,
        "model": "m",
        "degradations": [],
        "score": score,
        "reason": "",
    }


def rows_for(full_depth, score, tokens, scenarios=8):
    return [row(f"s{s}", DECAY, score, tokens, full_depth, 0.15) for s in range(scenarios)]


BASE = [row(f"s{s}", BASELINE, 4, 1000) for s in range(8)]


def test_each_setting_is_compared_with_the_same_baseline():
    rows = BASE + rows_for(1, 4, 300) + rows_for(3, 4, 600)

    results = analyze(rows)

    assert [(r.full_depth, r.summary.scenarios) for r in results] == [(1, 8), (3, 8)]
    assert all(r.summary.mean_difference == 0 for r in results)


def test_the_cheapest_setting_that_held_is_chosen():
    rows = BASE + rows_for(1, 4, 300) + rows_for(2, 4, 450) + rows_for(3, 4, 600)

    chosen = choose(analyze(rows), DECAY)

    assert chosen.full_depth == 1


def test_a_cheaper_setting_that_lost_quality_is_passed_over():
    rows = BASE + rows_for(1, 2, 300) + rows_for(3, 4, 600)

    chosen = choose(analyze(rows), DECAY)

    assert chosen.full_depth == 3


def test_nothing_is_chosen_when_nothing_held():
    rows = BASE + rows_for(1, 2, 300) + rows_for(3, 3, 600)

    assert choose(analyze(rows), DECAY) is None


def test_the_written_sweep_names_the_choice_and_says_when_there_is_none():
    rows = BASE + rows_for(1, 4, 300) + rows_for(3, 4, 600)

    text = render_sweep(analyze(rows))

    assert "full_depth=1" in text
    assert "No setting held quality" in text  # retrieval had no rows at all
