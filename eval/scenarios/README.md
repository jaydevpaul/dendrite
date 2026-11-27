# Eval scenarios

One JSON file per scenario. Each is a fixed conversation that ends in a branch:
the reader highlights a phrase in an assistant reply and asks about it. Every
turn before the branch question is written by hand and identical for all five
strategies, so the only thing that differs between them is what context they
send. The model writes only the answer to the branch question, and the judge
scores only that answer.

## Fields

| Field | Meaning |
|---|---|
| `id` | Same as the file name. |
| `split` | `tuning` or `reporting`. Fixed once written and never moved after a run — moving a scenario after seeing its numbers leaks the result into the choice. |
| `tests` | One or two sentences: what an arm has to get right here, and why it might not. |
| `turns` | The conversation, oldest first, alternating `user` / `assistant`, starting with `user`. |
| `turns[].anchored_text` | Optional, on a `user` turn only. That turn is itself a branch off the assistant turn before it, anchored on this phrase. Used for branches of branches. |
| `turns[].occurrence` | Optional, 1-based. Which occurrence of `anchored_text` in the parent is meant, when it appears more than once. Defaults to 1. |
| `branch.from_turn` | Index into `turns` of the assistant reply the final question branches from. Always the last turn. |
| `branch.anchored_text` | The highlighted phrase. Must appear in that reply. |
| `branch.occurrence` | As above. |
| `branch.question` | The question asked about the phrase. |
| `judge.must` | What a good answer has to do. |
| `judge.must_not` | What a good answer must not do. |
| `judge.reference` | A sample good answer, for the judge to compare against. |

`tests/test_eval_scenarios.py` checks every file against these rules.

## What the set covers

Each scenario targets one way an arm can fail. The kinds are spread across both
splits, so the settings tuned on one set are tested on the same kinds of
problem in the other.

- **Old constraint** — a fact from the first turns decides the answer, and the
  question does not mention it.
- **Revised fact** — a value stated early is corrected later; only the
  correction is right.
- **Detail a summary drops** — an exact number, name or code identifier deep in
  the chain, where a short summary is likely to lose it.
- **Decoy** — two similar people, projects or numbers; the answer must not mix
  them up.
- **Span is enough** — nothing earlier matters. Cheap arms should score as well
  as expensive ones; if they do not, the judge is rewarding length.
- **Parent is enough** — the answer needs the whole parent reply but nothing
  older.
- **Repeated phrase** — the highlighted phrase appears twice in the reply, and
  the anchor decides which one is meant.
- **Branch of a branch** — the needed fact sits in an earlier branch.
