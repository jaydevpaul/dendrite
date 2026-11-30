# Dendrite

**Branch any AI conversation from a single sentence, and send the model only the
context that branch needs.**







https://github.com/user-attachments/assets/aa2f60c7-f157-4667-925a-55bff00cc79f







▶ [32-second launch video](docs/media/dendrite-launch.mp4) ·
▶ [90-second walkthrough](docs/media/dendrite-walkthrough.mp4) ·
📊 [Eval results](EVAL.md)

---

## The problem

You're deep in a conversation with an AI and one sentence of an answer raises a
doubt. Today you have two bad options. Open a new chat and re-explain everything,
and the side conversation drifts off where you'll never find it again. Or ask
inline, derail the main thread, and scroll back up hunting for where you were.

Branching tools fix the navigation but quietly make a choice about context:
the branch either inherits the whole thread (wastes tokens and adds noise) or
starts clean (loses what it needs). None of them publish numbers behind that
choice. Dendrite is built to measure it.

## What it does

- **Branch from a span.** Highlight any phrase in an AI reply and ask about it.
  The branch stays attached to that exact phrase, and the main thread stays
  clean.
- **Navigate the conversation as a tree or a graph.** Click any branch to jump
  straight into it.
- **Choose the context per branch.** Five strategies sit behind one interface:

  | Strategy | What the branch's prompt contains |
  |---|---|
  | `FullInheritance` | Every ancestor message, word for word (the baseline) |
  | `ParentOnly` | Only the reply the span came from |
  | `SpanOnly` | Only the highlighted span, shown where it sits |
  | `HierarchicalDecay` | Span and parent in full, older messages as summaries |
  | `HierarchicalDecayWithRetrieval` | Decay, plus vector search that brings a summarized message back in full when the question needs it |

- **See exactly what each strategy would send.** The context inspector composes
  every strategy for a question without calling the model, and shows each
  prompt and its size side by side.

## What the eval found

25 hand-written scenarios (8 for tuning, 17 held back), every answer graded
1–5 by a stronger model, three runs each, with a quality margin fixed before
any results:

- **HierarchicalDecay** sent **27% fewer input tokens** but scored **0.37 points
  lower** than full history. That missed the pre-set bar of −0.25.
- **Retrieval** saved less (17%) and scored no better than plain decay.
- **ParentOnly / SpanOnly** lost **more than two points**: context clearly matters.
- The eval **caught a real bug**: a phrase that appears twice in a reply was
  ambiguous to the model. It's fixed, re-run, and both runs are reported.

The full method, tables, failures and limits are in **[EVAL.md](EVAL.md)**.

<img src="docs/media/results.png" alt="Answer quality against input tokens for the five strategies" width="720">

## How it works

- **A conversation is a graph.** Each message is a node; an edge links it to
  its parent and, for a branch, carries the highlighted span's offsets. Edges
  never move, and regenerating a reply adds a sibling instead of overwriting.
- **Ancestor walks are recursive SQL** (a recursive CTE in Postgres), scoped to
  one conversation inside the query, with a depth guard.
- **Composition** walks from the question up the chain, resolves which strategy
  applies (per-branch override, then the conversation default), and hands the
  chain to that strategy. Every strategy shares one system prompt and one way of
  rendering the question, so they differ only in which ancestors they send.
- **Summaries and embeddings are written in the background** by an arq worker
  on Redis, for every message. Summary length is a share of the original (15%,
  held between 25 and 200 words). A queue outage never fails a request; backfill
  commands catch up afterwards.
- **Retrieval** is pgvector cosine search scoped to the branch's own ancestors,
  with a timeout so a slow embedder degrades to plain decay instead of failing.
- **Replies stream** over server-sent events, read with `fetch` and a stream
  reader. Each generation's exact prompt, strategy and token counts are stored,
  so any answer can be traced back to what the model was sent.
- **Replies render as markdown,** with a source-offset map so a highlight in the
  rendered text maps back to exact offsets in the stored text.

## Stack

| | |
|---|---|
| Backend | Python 3.11+, FastAPI, SQLAlchemy (async), Alembic, Pydantic |
| Data | Postgres 18 + pgvector (one system, no separate vector store), Redis + arq |
| Models | OpenAI API: generation, summaries, judge, `text-embedding-3-small` |
| Frontend | React 18, TypeScript, Vite, TanStack Query, Tailwind CSS |
| Auth | argon2 password hashes, JWT in an HttpOnly cookie, same-origin via the Vite proxy |
| Tests | 824 backend (pytest), 96 frontend (Vitest) |

## Run it locally

You need Docker, Python 3.11+, and Node 20+.

```bash
docker compose up -d                 # Postgres (host port 5433) and Redis

python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
alembic upgrade head

uvicorn app.main:app --reload --port 8000           # the API
arq app.worker.WorkerSettings                       # background summaries and embeddings

cd frontend && npm install && npm run dev           # http://localhost:5173
```

The app runs on a **fake LLM client** by default, so it works without an API
key. For real replies, add a `.env` at the repo root:

```bash
DENDRITE_LLM_CLIENT=openai
DENDRITE_LLM_API_KEY=sk-...
```

Tests: `pytest` from the repo root, and `npm test` in `frontend/`.

## Repository layout

```
app/          FastAPI backend: models, routes, services, context strategies, LLM clients, worker
frontend/     React app: chat thread, span branching, branch navigator, context inspector
eval/         The eval: scenarios, loader, runner, judge, report, tuning sweep, results
tests/        Backend tests, including the eval's own
alembic/      Database migrations
docs/         Decision record, design notes, progress log
```

The design decisions, including the ones that were changed and why, are in
[`docs/Dendrite_Decision_Record.md`](docs/Dendrite_Decision_Record.md).
Ideas deliberately not built yet are in [`ROADMAP.md`](ROADMAP.md).
