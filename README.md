# OmniResolve (version 2)

OmniResolve is a FastAPI support-ticket service. A customer submits ticket text. A LangGraph agent classifies it, looks up similar past tickets, then either:

- **TRIAGE** — diagnose, run a tool (password reset), reflect, persist as resolved
- **BILLING** — propose a refund, **pause for staff approval**, then post the refund or send the ticket back to diagnosis

Tickets live in **Postgres**. Resolved tickets are also embedded into **Qdrant** so later tickets can retrieve similar resolutions.

There is no chat widget, no Twitter intake, no multi-tenant accounts, and no Alembic. Tables are created with `Base.metadata.create_all()`.

---

## How a ticket moves through the system

```
POST /tickets/  { "ticket_text": "..." }
        │
        ▼
ticket_processing.process_ticket_text
  1. INSERT row in Postgres (status=processing, type=PENDING)
  2. graph.invoke({ ticket_text, ticket_id }, thread_id=str(id))
        │
        ▼
  START → supervisor → knowledge_base → billing | triage
        │
        ├─ TRIAGE
        │    triage → diagnosis (+ kb_context) → action_taken
        │      (reset_password tool if LOGIN/password)
        │    → reflection ──► diagnosis (retry, max 3)
        │                  └► messages_node → END
        │    status = resolved if action_ok else open
        │    upsert vector into Qdrant
        │
        └─ BILLING
             billing → refund_approval  [LangGraph interrupt]
             ticket saved as status=pending_approval
             refund is NOT posted yet

POST /tickets/{id}/approve-refund  { "approved": true|false }  (staff JWT)
        │
        ├─ approved=true  → refund_node.post_refund → messages_node → END
        │                   status=resolved, upsert Qdrant
        └─ approved=false → diagnosis → action_taken → reflection → END
```

Statuses you will see on `items.status`:

| status | meaning |
|---|---|
| `processing` | graph is running (brief) |
| `pending_approval` | billing ticket waiting on staff |
| `resolved` | action succeeded (`action_ok=True`) |
| `open` | graph finished but action was not confirmed |

---

## HTTP API

| Method | Path | Auth | What it does |
|---|---|---|---|
| POST | `/auth/login` | no | Staff JWT |
| GET | `/auth/me` | Bearer | Current staff user |
| POST | `/tickets/` | rate-limited | Submit ticket, run graph |
| GET | `/tickets/` | no | List tickets (newest first) |
| GET | `/tickets/{id}` | no | Read one ticket |
| POST | `/tickets/{id}/approve-refund` | Bearer | Approve or reject a refund |
| POST/GET/PATCH/DELETE | `/items/...` | Bearer | Staff CRUD; POST also runs the graph |

Default staff (from `.env`): `admin@example.com` / `changethis`.

---

## Run

Needs Postgres on `5432`, Qdrant on `6333`, and Ollama with `llama3.2:3b` (chat) plus `nomic-embed-text` (embeddings).

```bash
docker start omniresolve-postgres omniresolve-qdrant   # if you already created them
# or:
docker run -d --name omniresolve-postgres \
  -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=omniresolve -p 5432:5432 postgres:16-alpine
docker run -d --name omniresolve-qdrant -p 6333:6333 qdrant/qdrant

cd /Users/mac/IdeaProjects/omniresolve
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --reload
```

Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

```bash
.venv/bin/python -m pytest tests/test_ticket_paths.py -q
```

Embeddings try, in order: sentence-transformers → OpenAI (`OPENAI_API_KEY`) → Ollama `nomic-embed-text` → hash fallback.

---

## File map

Layout is the original tree. New file: `app/services/qdrant_service.py`. Everything else is an existing path that was filled in or extended.

```
omniresolve/
├── .env                      runtime secrets / URLs
├── requirements.txt          Python packages
├── pytest.ini                tests import from repo root
├── sql_app.db                leftover SQLite file (unused in v2)
├── agent/                    LangGraph agent (classify + act)
└── app/                      FastAPI, Postgres, Qdrant
```

### Root

**`.env`**  
Loaded by `app/core/config.py`. Current keys:

- `DATABASE_URL=postgresql://postgres:postgres@localhost:5432/omniresolve`
- `QDRANT_URL=http://localhost:6333`
- `SECRET_KEY`, `FIRST_SUPERUSER`, `FIRST_SUPERUSER_PASSWORD`

**`requirements.txt`**  
FastAPI stack, SQLAlchemy, `psycopg2-binary`, LangGraph, `langchain-ollama`, `qdrant-client`, `openai`, pytest. `sentence-transformers` is only installed on Python &lt; 3.14 (no Torch wheel on 3.14).

**`pytest.ini`**  
`pythonpath = .` so tests can `import app` and `import agent`.

**`sql_app.db`**  
Old SQLite database from v1. The app no longer points at it.

---

### `agent/` — the LangGraph agent

The agent does not talk to FastAPI routers or JWT. It **does** lazy-import Qdrant from `app.services.qdrant_service` inside the knowledge-base node. The API calls it with `graph.invoke(...)`.

**`agent/__init__.py`**  
Package docstring. No code.

**`agent/state.py`** — shared graph state and parsers

- `TicketType`: `BILLING` | `TRIAGE`
- `TriageCategory`: `LOGIN` | `PAYMENT` | `ACCOUNT` | `BUG` | `OTHER`
- `parse_ticket_type` / `parse_triage_category` / `parse_action` — coerce messy LLM text into one label or a short verb phrase (max 6 words / 80 chars)
- `TicketState` (Pydantic) is the graph state:

| field | role |
|---|---|
| `ticket_text` | raw customer text |
| `ticket_type` | BILLING or TRIAGE |
| `category` | triage category |
| `diagnosis` | root-cause text |
| `action_taken` | short verb phrase |
| `action_ok` | reflection / refund success |
| `retry_count` | reflection loop (max 3) |
| `reflection` | last YES/NO verdict |
| `kb_context` | similar-ticket resolutions for the diagnosis prompt |
| `ticket_id` | Postgres `items.id` |
| `refund_amount` | parsed dollar amount |
| `refund_approved` | staff decision |
| `skip_billing` | reject-fallback: skip billing on a fresh invoke |
| `tool_result` | last tool return string |
| `messages` | LangGraph message list (`add_messages` reducer) |

**`agent/supervisor.py`** — first node  
Asks `llama3.2:3b` to label the ticket `BILLING` or `TRIAGE`. Returns `{ticket_type}`.

**`agent/nodes.py`** — tools and every other node

Tools (plain Python, not LLM text):

- `reset_password(email)` — records a reset; returns `"Password reset email sent to …"`
- `post_refund(ticket_id, amount)` — records a refund; **only called after approval**
- `TOOL_LOG` — in-process list of tool calls (used by tests)

Helpers: `extract_email`, `extract_amount`.

Nodes:

| function | does |
|---|---|
| `knowledge_base_node` | embed ticket, Qdrant top-3, store `kb_context` |
| `triage_node` | LOGIN / PAYMENT / ACCOUNT / BUG / OTHER |
| `diagnosis_node` | root cause; appends `kb_context` when present |
| `action_taken_node` | LLM picks an action; calls `reset_password` for LOGIN/password |
| `reflection_node` | YES/NO; increments `retry_count` |
| `massages_node` | one-sentence summary (name is historical) |
| `billing_node` | billing verb phrase + `refund_amount`; does **not** post |
| `refund_approval_node` | `interrupt()` — graph pauses here |
| `refund_node` | calls `post_refund`, sets `action_ok=True`, logs an `AIMessage` |

Every tool call is appended to `messages` as `AIMessage("Tool call name(args) -> result")`.

**`agent/graph.py`** — wiring and compile

```
START → supervisor → knowledge_base
                      ├─ triage → diagnosis → action_taken → reflection
                      │                         reflection → diagnosis | messages_node
                      ├─ billing → refund_approval
                      │              ├─ approved → refund → messages_node
                      │              └─ rejected → diagnosis
                      └─ skip_billing (reject fallback) → diagnosis
messages_node → END
```

Compiled with `MemorySaver()` so interrupts can resume. `thread_id` is the ticket id (string). Invoke **must** pass `config={"configurable": {"thread_id": "..."}}`.

---

### `app/` — HTTP, Postgres, Qdrant

**`app/main.py`** — process entry

On import:

1. `Base.metadata.create_all(bind=engine)` — create `users` and `items` in Postgres
2. `ensure_collection()` — create Qdrant `resolved_tickets` (errors are printed, not fatal)
3. `_seed_staff()` — insert `FIRST_SUPERUSER` if missing

Then builds `FastAPI(title="OmniResolve")` and mounts `/auth`, `/tickets`, `/items`.

**`app/__init__.py`**  
Empty package marker.

#### `app/core/` — settings and security

**`app/core/config.py`**  
`Settings` via pydantic-settings. Important fields: `database_url`, `qdrant_url`, `qdrant_collection`, embedding model names, JWT `secret_key` / `algorithm` / expiry, staff email/password aliases, ticket rate limit (10 / 60s). Singleton: `settings`.

**`app/core/security.py`**  
`hash_password` / `verify_password` (bcrypt). `create_access_token` / `decode_access_token` (PyJWT, `sub` = user id).

**`app/core/rate_limit.py`**  
In-memory sliding window by client IP. Used on `POST /tickets/`. Raises 429.

#### `app/db/` — SQLAlchemy engine

**`app/db/base.py`**  
`Base = declarative_base()`. Models register tables on `Base.metadata`.

**`app/db/session.py`**  
`engine` from `settings.database_url` (Postgres; sqlite `check_same_thread` still supported). `SessionLocal`. `get_db()` yields a session per request.

#### `app/models/` — tables (unchanged field names)

**`app/models/item.py`** — table `items`

`id`, `ticket_text`, `ticket_type`, `category`, `diagnosis`, `action`, `summary`, `status`, `timestamp`.

**`app/models/user.py`** — table `users`

`id`, `email`, `hashed_password`, `is_active`.

**`app/models/__init__.py`**  
Imports `Item` and `User` so `create_all` sees both tables.

#### `app/schemas/` — request/response shapes (unchanged names)

**`app/schemas/item.py`**  
`ItemCreate` (only `ticket_text`). `ItemUpdate` (all optional). `ItemResponse` (persisted row). `ItemSubmitResponse` adds `action_taken`, `action_ok`, `messages`.

**`app/schemas/user.py`**  
`UserCreate`, `UserUpdate`, `UserResponse` (never includes the hash).

**`app/schemas/auth.py`**  
`LoginRequest`, `Token`.

**`app/schemas/__init__.py`**  
Re-exports the public schema classes.

#### `app/crud/` — SQL only

**`app/crud/item.py`**  
`get_item`, `get_items` (id desc), `create_item(**fields)`, `update_item`, `delete_item`.

**`app/crud/users.py`**  
`get_user`, `get_user_by_email`, `get_users`, `authenticate_user`, `create_user` (hashes password), `update_user`, `delete_user`.

**`app/crud/user.py`**  
Re-exports `users.py` for the older import path.

**`app/crud/__init__.py`**  
Re-exports item + user helpers. Routers should go through this package.

#### `app/api/` — HTTP routes

**`app/api/deps.py`**  
`get_current_user` — Bearer JWT → `users.id`. `limit_tickets` — rate limiter instance.

**`app/api/auth.py`**  
`POST /auth/login`, `GET /auth/me`. No public registration.

**`app/api/tickets.py`**  
Public intake + listing, plus staff refund gate:

- `POST /tickets/` → `process_ticket_text`
- `GET /tickets/`, `GET /tickets/{id}`
- `POST /tickets/{id}/approve-refund` body `{ "approved": bool }` → `approve_or_reject_refund`

**`app/api/routes.py`**  
Staff `/items` CRUD. All routes require login. `POST /items/` also runs the graph.

**`app/api/__init__.py`**  
Empty package marker.

#### `app/services/` — glue between HTTP, graph, stores

**`app/services/ticket_processing.py`** — the orchestrator

- `process_ticket_text(db, ticket_text)`  
  Create row → invoke graph with `thread_id=str(id)` → if `__interrupt__`, save `pending_approval` and return; else save `resolved`/`open` and upsert Qdrant.
- `approve_or_reject_refund(db, ticket_id, approved)`  
  Resume with `Command(resume={"approved": ...})`. If the in-memory checkpoint is gone: approved still calls `post_refund`; rejected re-invokes with `skip_billing=True`.
- `graph_response` — turn LangGraph messages / interrupts into JSON.

**`app/services/qdrant_service.py`** — vector index

| function | does |
|---|---|
| `get_client` | Qdrant at `QDRANT_URL`, or `:memory:` |
| `ensure_collection` | create `resolved_tickets` (cosine, size from embedder) |
| `embed_text` | ST → OpenAI → Ollama → hash |
| `upsert_ticket(id, text, resolution)` | payload `{ticket_id, ticket_text, resolution}` |
| `search_similar(text, top_k=3)` | nearest resolved tickets |

**`app/services/__init__.py`**  
Exports `process_ticket_text` and `approve_or_reject_refund`.

---

### `tests/`

**`tests/test_ticket_paths.py`**  
LLM is mocked (`ChatOllama.invoke`). Qdrant search/upsert are patched except the in-memory Qdrant unit test.

| test | asserts |
|---|---|
| `test_billing_ticket_pauses_for_refund_approval` | BILLING → `pending_approval`, no `post_refund` |
| `test_triage_ticket_is_saved` | TRIAGE → resolved, `reset_password` in messages, Qdrant upsert |
| `test_approved_refund_posts_and_resolves` | approve → resolved, `post_refund` ran |
| `test_rejected_refund_routes_back_to_diagnosis` | reject → diagnosis text, no refund |
| `test_knowledge_base_appends_similar_tickets_before_diagnosis` | diagnosis prompt contains past resolution |
| `test_qdrant_upsert_and_search_in_memory` | collection + upsert + search |

---

## Data stores

**Postgres `users`** — staff accounts. Seeded from `.env`.

**Postgres `items`** — one row per ticket. Field names match the original schema (`ticket_text`, `ticket_type`, `category`, `diagnosis`, `action`, `summary`, `status`, `timestamp`).

**Qdrant `resolved_tickets`** — one vector per **resolved** ticket. Payload: `ticket_id`, `ticket_text`, `resolution`.

The in-graph checkpointer is `MemorySaver` (process memory). Refund approval must hit the same running app process, or the approve path falls back to posting the refund directly / re-running diagnosis.

---

## Verified locally

- `pytest tests/test_ticket_paths.py` — 6 passed
- Postgres `omniresolve` database contains tables `items` and `users`
- Qdrant collection `resolved_tickets` exists and accepts upsert + search
- `POST /auth/login` returns a JWT
- OpenAPI includes `POST /tickets/{ticket_id}/approve-refund`
