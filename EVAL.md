# Dendrite eval: how much context does a branch actually need?

**Short answer:** less than the whole history, but not by as much as I hoped.
Summarizing older messages cut input tokens by **27%**, and cost **0.37 points**
of answer quality on a 1–5 scale. That missed the bar I set before running
anything. Sending only the parent message or only the highlight lost over two
points.

This page explains the question, the method, the results (good and bad), and
how to rerun it. The raw results are in [`eval/results/`](eval/results/).

---

## The question

In Dendrite you highlight a span inside an AI reply and branch from it. The
branch needs *some* of the conversation above it as context. Every branching
tool picks one of two answers: send the whole thread (wastes tokens, adds noise)
or start clean (loses information). Dendrite has five strategies behind one
interface so they can be measured instead of argued about:

| Strategy | What the branch's prompt contains |
|---|---|
| `FullInheritance` | Every ancestor message, word for word. **The baseline.** |
| `ParentOnly` | Only the reply the span came from. |
| `SpanOnly` | Only the highlighted span (shown with the sentence around it). |
| `HierarchicalDecay` | The span and parent in full; older messages as summaries. |
| `HierarchicalDecayWithRetrieval` | Decay, plus vector search that swaps a summary back to full text when the question needs it. |

## The metric, and why it changed

My first plan was **quality per token**: judge score divided by tokens. I
dropped it before running anything, because a ratio rewards being cheap whether
or not the answer is any good. A 2/5 answer on 100 tokens scores 20 per thousand
tokens; a 5/5 answer on 1,000 tokens scores 5. The ratio ranks the bad answer
four times higher.

The final rule has two parts, both against `FullInheritance` on the same
scenarios:

1. **Quality must hold.** For each scenario, take the strategy's score minus
   full history's score. Average those differences, and compute a 95% bootstrap
   interval (10,000 resamples, seeded). The strategy passes only if the **low
   end** of that interval is above **−0.25**. The margin was fixed before the
   first run and never moved.
2. **Then, and only then, tokens saved count.** The headline is input tokens
   (what the strategy controls), with input plus output always quoted beside it.
   Savings are averaged per scenario, so one long scenario can't dominate.

"Could not tell" is a fail, not a pass: if the interval is too wide to rule out
a bigger drop, the saving isn't claimed.

## Method

- **25 hand-written multi-turn scenarios**
  ([`eval/scenarios/`](eval/scenarios/)), each ending in a branch question about
  a highlighted phrase. Each one targets a way a strategy can fail: an old
  constraint the question doesn't mention, a fact corrected later, a detail a
  summary would drop, a decoy with a similar name, a phrase that appears twice.
- **Split before any run:** 8 scenarios for **tuning** settings, 17 held back
  for **reporting**. No scenario ever moves between sets.
- **Each scenario is answered 3 times by every strategy**, so 255 graded answers
  per reporting run.
- **The judge** is a stronger model than the one answering. It is blind to the
  strategy, scores 1–5 against the scenario's must / must-not list and a
  reference answer, and is told that length earns nothing.
- **Models:** answers and summaries on `gpt-5.6-luna`, judge on
  `gpt-5.6-terra`, embeddings on `text-embedding-3-small`.

### Tuning first

The two decay strategies have settings: how many levels stay in full, how long
a summary is, and how many summaries retrieval may promote. These were swept on
the **tuning** scenarios only (36 settings, 592 graded answers):

- Plain decay: **no setting held quality**, so the defaults stayed.
- Retrieval: **one setting of 24 passed** (4 levels in full, at most 2
  promotions). Every setting next to it failed, so I flagged it as probably
  luck before the reporting run. It was: it did not hold on the held-out
  scenarios.

Full table: [`eval/results/sweep.md`](eval/results/sweep.md).

## Results

### Run 2 (current)

| Strategy | Mean score | Difference vs full | 95% interval | Quality held? | Input tokens | Input saved | Input + output saved |
|---|---|---|---|---|---|---|---|
| FullInheritance | 4.67 | — | — | baseline | 1,070 | — | — |
| HierarchicalDecay | 4.29 | −0.37 | −0.75 to −0.06 | **no** | 749 | 27% | 20% |
| HierarchicalDecayWithRetrieval | 4.33 | −0.33 | −0.59 to −0.10 | **no** | 861 | 17% | 13% |
| ParentOnly | 2.39 | −2.27 | −3.00 to −1.49 | **no** | 367 | 63% | 51% |
| SpanOnly | 2.25 | −2.41 | −3.08 to −1.71 | **no** | 203 | 80% | 64% |

Savings are shown for the record. By the rule above none of them is claimed,
because no strategy held quality.

![Answer quality against input tokens, run 2](docs/media/results.png)

### Run 1 (before the highlight fix)

| Strategy | Mean score | Difference | 95% interval | Input tokens | Input saved |
|---|---|---|---|---|---|
| FullInheritance | 4.39 | — | — | 982 | — |
| HierarchicalDecay | 4.22 | −0.18 | −0.41 to +0.08 | 660 | 30% |
| HierarchicalDecayWithRetrieval | 4.20 | −0.20 | −0.49 to +0.06 | 772 | 19% |
| ParentOnly | 2.39 | −2.00 | −2.78 to −1.20 | 279 | 69% |
| SpanOnly | 1.96 | −2.43 | −3.08 to −1.75 | 115 | 87% |

Run 1 looked closer, but a bug (below) was dragging every strategy down on one
scenario, which hid part of the gap. Both runs are kept; run 2 is the honest
one. Full reports: [run 1](eval/results/reporting.md),
[run 2](eval/results/reporting-2.md), including every answer scored 2 or lower
with the judge's reason.

## What I learned

**1. The eval found a real bug.** In `repeated-phrase-cheaper-one`, the phrase
"the cheaper one" appears twice in a reply: once about a phone plan, once about
broadband. The prompt showed the model only the highlighted *words*, not where
they sat, so it could not tell which was meant. Every strategy, full history
included, scored 1 on all three repeats. The fix shows the highlight inside up
to 200 characters of the reply around it, marked `[[like this]]`. Scores on that
scenario went from 1 to 4–5.

**2. Tuning results can lie.** The retrieval setting that won on the tuning
scenarios fell apart on the held-out ones. Without a separate reporting set, it
would have been reported as a win.

**3. Summaries keep the gist and lose procedures.** In `parent-only-step-list`,
exact step-by-step instructions sat in an older message that got summarized.
The decay strategies lost the steps and told the user to create a new drive
pool, which can erase data. A summary that keeps lists and numbered steps word
for word is the obvious next thing to try.

**4. Context matters a lot.** Cutting to the parent or the span alone saves the
most tokens and loses more than two points out of five. "Start clean" is not a
real option for follow-ups deep in a conversation.

**5. Retrieval did not earn its cost here.** It scored about the same as plain
decay while saving less.

## Limits

- **17 reporting scenarios** is small. The intervals are wide, and a larger set
  could move a strategy across the line in either direction.
- **The judge is a model, not a person.** The rubric and reference answers
  reduce the noise; they don't remove it.
- **The scenarios are hand-written,** not drawn from real users' chats.
- **One model family** answered everything. Another model might use summaries
  better or worse.

## Rerunning it

The reporting run costs about $2 of API credit and takes about 20 minutes.
Answers and judging run in parallel per scenario. A rerun with the same
`--out` file skips whatever is already saved.

```bash
# Free plumbing check with the fake client
python -m eval.run --split reporting --out eval/results/smoke.jsonl --fake

# The real run (needs DENDRITE_LLM_API_KEY in .env)
python -m eval.run --split reporting --out eval/results/run-3.jsonl
python -m eval.report eval/results/run-3.jsonl --out eval/results/run-3.md

# The tuning sweep (~$4, a few hours)
python -m eval.sweep --out eval/results/sweep.jsonl --report eval/results/sweep.md
```

Code: [`eval/`](eval/) (loader, runner, judge, report, sweep) with tests in
[`tests/test_eval_*.py`](tests/).
