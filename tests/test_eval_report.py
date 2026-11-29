"""The eval report: results file in, the headline table out.

The rule being implemented: an arm's token saving counts only if its answers
are not worse than full inheritance's by more than a quarter point, judged by
the low end of a 95% interval on the paired score difference. Most of these
tests pin a way that rule could be computed subtly wrong and still look fine.
"""

import json

import pytest

from app.context.compose import STRATEGIES
from eval.report import (
    BASELINE,
    MARGIN,
    bootstrap_interval,
    read_rows,
    render,
    summarize,
)


def row(scenario, strategy, score, input_tokens=1000, output_tokens=100, repeat=1, reason=""):
    return {
        "scenario_id": scenario,
        "split": "reporting",
        "repeat": repeat,
        "strategy": strategy,
        "answer": "an answer",
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model": "m",
        "degradations": [],
        "score": score,
        "reason": reason,
    }


def pair(scenario, full_score, arm_score, arm="SpanOnly", **arm_tokens):
    return [row(scenario, BASELINE, full_score), row(scenario, arm, arm_score, **arm_tokens)]


def arm_of(summaries, name):
    return next(summary for summary in summaries if summary.strategy == name)


# --- the interval -----------------------------------------------------------------


def test_the_interval_of_identical_differences_is_that_value():
    assert bootstrap_interval([0.5] * 10) == (0.5, 0.5)


def test_the_interval_contains_the_mean():
    diffs = [0, -1, 0, 1, 0, -2, 0, 0, 1, 0]
    low, high = bootstrap_interval(diffs)
    assert low <= sum(diffs) / len(diffs) <= high
    assert low < high


def test_the_interval_is_the_same_every_time():
    """A seeded resample, so rerunning the report never moves a pass to a fail."""
    diffs = [0, -1, 0, 1, 0, -2, 0, 0, 1, 0]
    assert bootstrap_interval(diffs) == bootstrap_interval(diffs)


def test_no_differences_is_an_error():
    with pytest.raises(ValueError):
        bootstrap_interval([])


# --- quality held ------------------------------------------------------------------


def test_scores_are_averaged_over_repeats_first():
    rows = [
        row("a", BASELINE, 4, repeat=1),
        row("a", BASELINE, 4, repeat=2),
        row("a", "SpanOnly", 3, repeat=1),
        row("a", "SpanOnly", 5, repeat=2),
    ]

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.mean_score == 4
    assert span.mean_difference == 0


def test_an_arm_as_good_as_the_baseline_holds_quality():
    rows = [r for s in range(10) for r in pair(f"s{s}", 4, 4)]

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.low == 0
    assert span.quality_held


def test_the_difference_is_paired_by_scenario():
    """Scenarios range from easy to hard, the arm always a hair behind. Paired,
    that is a tight interval just under zero, which passes. Compared as two
    plain averages the scenario spread would swamp it."""
    rows = []
    for index, full in enumerate([5, 5, 4, 4, 3, 3, 2, 2, 5, 4] * 2):
        arm = full - 1 if index == 0 else full
        rows += pair(f"s{index}", full, arm)

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.mean_difference == pytest.approx(-0.05)
    assert span.low > MARGIN
    assert span.quality_held


def test_an_arm_a_point_worse_everywhere_fails():
    rows = [r for s in range(10) for r in pair(f"s{s}", 5, 4)]

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.high < MARGIN
    assert not span.quality_held


def test_too_noisy_to_tell_does_not_count_as_held():
    """Mean difference only -0.2, inside the margin - but one big miss in five
    scenarios is not enough evidence. 'Could not tell' is not a pass."""
    rows = [r for s in range(4) for r in pair(f"s{s}", 4, 4)] + pair("s4", 5, 4)

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.mean_difference == pytest.approx(-0.2)
    assert span.low < MARGIN
    assert not span.quality_held


def test_a_scenario_the_baseline_has_no_answer_for_is_left_out():
    rows = [r for s in range(5) for r in pair(f"s{s}", 4, 4)]
    rows.append(row("orphan", "SpanOnly", 1))

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.scenarios == 5
    assert span.mean_difference == 0


def test_the_baseline_is_not_compared_with_itself():
    rows = [r for s in range(5) for r in pair(f"s{s}", 4, 4)]

    full = arm_of(summarize(rows), BASELINE)

    assert full.mean_difference is None
    assert full.low is None
    assert full.quality_held is None


# --- tokens saved -------------------------------------------------------------------


def test_the_saving_is_the_mean_of_each_scenarios_saving():
    """Not one total divided by another: that would let the longest scenario
    decide the whole number. Here one scenario saves 50% and one saves
    nothing, so the saving is 25% - a ratio of totals would say about 5%."""
    rows = [
        row("a", BASELINE, 4, input_tokens=100, output_tokens=0),
        row("a", "SpanOnly", 4, input_tokens=50, output_tokens=0),
        row("b", BASELINE, 4, input_tokens=1000, output_tokens=0),
        row("b", "SpanOnly", 4, input_tokens=1000, output_tokens=0),
    ]

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.input_saved == pytest.approx(0.25)
    assert span.total_saved == pytest.approx(0.25)


def test_input_and_output_are_kept_apart():
    rows = []
    for s in range(5):
        rows += [
            row(f"s{s}", BASELINE, 4, input_tokens=1000, output_tokens=200),
            row(f"s{s}", "SpanOnly", 4, input_tokens=400, output_tokens=200),
        ]

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.mean_input == 400
    assert span.mean_output == 200
    assert span.input_saved == pytest.approx(0.6)
    assert span.total_saved == pytest.approx(1 - 600 / 1200)


def test_a_missing_token_count_is_skipped_not_counted_as_zero():
    """A null count means the provider never reported one. Read as zero it
    would look like a free answer and inflate the saving."""
    rows = [
        row("a", BASELINE, 4, input_tokens=1000),
        row("a", "SpanOnly", 4, input_tokens=500, repeat=1),
        row("a", "SpanOnly", 4, input_tokens=None, repeat=2),
    ]

    span = arm_of(summarize(rows), "SpanOnly")

    assert span.mean_input == 500


# --- the written report -------------------------------------------------------------


def test_every_strategy_gets_a_row_in_order():
    rows = []
    for s in range(5):
        rows += [row(f"s{s}", name, 4) for name in STRATEGIES]

    summaries = summarize(rows)

    assert [summary.strategy for summary in summaries] == list(STRATEGIES)


def test_a_saving_is_only_claimed_where_quality_held():
    rows = []
    for s in range(10):
        rows += [
            row(f"s{s}", BASELINE, 5, input_tokens=1000),
            row(f"s{s}", "SpanOnly", 3, input_tokens=100),
            row(f"s{s}", "ParentOnly", 5, input_tokens=500),
        ]

    text = render(summarize(rows), rows)
    lines = {line.split("|")[1].strip(): line for line in text.splitlines() if line.startswith("| ")}

    assert "50%" in lines["ParentOnly"] and "yes" in lines["ParentOnly"]
    assert "not claimed" in lines["SpanOnly"]


def test_the_low_scores_are_listed_with_the_judges_reason():
    rows = pair("s0", 5, 4) + [row("s1", BASELINE, 5), row("s1", "SpanOnly", 1, reason="used the old date")]

    text = render(summarize(rows), rows)

    assert "used the old date" in text
    assert "s1" in text


def test_results_are_read_back_from_the_file(tmp_path):
    path = tmp_path / "results.jsonl"
    rows = pair("a", 4, 4)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")

    assert read_rows(path) == rows
