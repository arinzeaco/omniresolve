# OmniResolve

OmniResolve is a FastAPI support-ticket service. A customer submits ticket text. A LangGraph agent classifies it, looks up similar past tickets, then either:

- **TRIAGE** — diagnose, run a tool (password reset), reflect, persist as resolved
- **BILLING** — propose a refund, **pause for staff approval**, then post the refund or send the ticket back to diagnosis

Tickets live in **Postgres**. Resolved tickets are also embedded into **Qdrant** so later tickets can retrieve similar resolutions.

Accounts are multi-tenant. `POST /companies/register` creates a company and its first admin, and returns that company's `api_key`. Staff of a company are `admin` or `staff`. `POST /auth/register` creates a personal account with no company. A ticket, a PDF, and an FAQ widget key each belong to one company or one person, never both.

Two widgets:

- **Ticket chat** — `POST /chat` with the company `api_key` (`X-API-Key` or the body). Runs the ticket graph and stores the ticket on that company.
- **FAQ widget** — `POST /widget/chat` with a separate hashed widget key. Answers from that owner's published PDFs and writes nothing.

There is no Twitter intake and no Alembic. Tables are created with `Base.metadata.create_all()`. Columns added after a database already existed are applied with small `ALTER TABLE` helpers in `app/main.py`.

---

## How a ticket moves through the system

```
Personal account:  POST /tickets/   Authorization: Bearer <jwt>
Company site:      POST /chat       X-API-Key: <company api_key>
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

POST /tickets/{id}/approve-refund  { "approved": true|false, "amount": optional }  (company JWT)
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
| POST | `/auth/register` | no | Personal account and a JWT. `company_id` and `api_key` are null |
| POST | `/auth/login` | no | JWT. A company login also returns `company_id`, `api_key`, and `role` |
| GET | `/auth/me` | Bearer | Current user |
| POST | `/companies/register` | no | Company, first admin, company `api_key`, and a JWT |
| POST | `/companies/users/invite` | company admin | Email a staff invite. Body is `email` only |
| POST | `/companies/users/{id}/resend-invite` | company admin | Email a new link for a pending invite |
| POST | `/companies/users/{id}/promote-admin` | company admin | Change a staff member in this company to admin |
| GET | `/companies/users` | company admin | List users in this company |
| PATCH | `/companies/users/{id}` | company admin | Update a user in this company |
| GET | `/companies/invites/{token}` | no | Page where the invited person sets a password |
| POST | `/companies/invites/{token}/accept` | no | Set the password and activate the staff account |
| POST | `/chat` | company `api_key` | Run the graph and store the ticket on that company |
| POST | `/widget/chat` | FAQ widget key | Answer from published PDFs. Not stored |
| POST | `/documents/upload` | admin, or a personal account | Save a PDF and start indexing. The widget stays off until publish |
| GET | `/documents` | Bearer | Documents for this company, or for this person |
| POST | `/documents/{id}/publish` | owner | Make a ready version live. The previous version of that file goes offline |
| POST | `/documents/{id}/unpublish` | owner | Take this version off the widget |
| POST | `/documents/widget-key` | admin, or a personal account | Create or replace the FAQ key. The plain key is in this response only |
| GET | `/documents/widget-key` | Bearer | Prefix of the active FAQ key. `404` if none exists |
| POST | `/tickets/` | personal Bearer | Submit a ticket for this person and run the graph |
| GET | `/tickets/` | personal Bearer | This person's tickets, newest first |
| GET | `/tickets/{id}` | personal Bearer | One ticket owned by this person |
| POST | `/tickets/{id}/email` | personal Bearer, or company `api_key` | Resume a ticket that is waiting for an email |
| POST | `/tickets/{id}/verify` | personal Bearer, or company `api_key` | Answer the identity questions on a password reset |
| POST | `/tickets/{id}/approve-password-reset` | company Bearer | Approve a password reset. `identity_verified` must be true, and the approval must be within 15 minutes |
| POST | `/tickets/{id}/approve-refund` | company Bearer | Approve or reject a refund. Optional `amount` overrides the proposal |
| POST | `/tickets/{id}/mark-repeat` | company Bearer | Staff confirm the same problem came back |
| POST | `/tickets/{id}/mark-helpful` | company Bearer | Raise that resolution's stored rating by 0.1, capped at 1.0 |
| POST/GET/PATCH/DELETE | `/items/...` | company Bearer | This company's tickets. POST also runs the graph |

`POST /tickets/`, `POST /chat`, and `POST /widget/chat` share the ticket rate limit (10 requests / 60 seconds per IP). Company staff cannot call the personal `/tickets/` list. A personal account cannot approve refunds or call `/items/`.

Upload and the FAQ key are admin-only inside a company. A personal account manages its own PDFs and its own FAQ key. The company `api_key` opens tickets. The FAQ widget key only answers from published PDFs.

Default company admin (from `.env`, attached to a company named OmniResolve): `admin@example.com` / `changethis`.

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

Staging and production use the same Compose file. Copy the env file, replace the `change_me` secrets, then build:

```bash
cp .env.staging .env    # or: cp .env.production .env
docker compose up --build
```

The API is on port 8000. Postgres is 16 and Qdrant is on 6333, both with named volumes. `OLLAMA_HOST` points at Ollama on the machine running Docker. Set `CORS_ORIGINS` to the dashboard origin when it is not localhost. Set `FIRST_SUPERUSER` and `FIRST_SUPERUSER_PASSWORD` before the first boot. That pair becomes the OmniResolve company admin.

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

- `DATABASE_URL=postgresql://mac@localhost:5432/omniresolve`
- `QDRANT_URL=http://localhost:6333`
- `QDRANT_COLLECTION` (default `resolved_tickets`)
- `SECRET_KEY`, `RESEND_API_KEY`, `RESEND_FROM_EMAIL`
- `FIRST_SUPERUSER`, `FIRST_SUPERUSER_PASSWORD`

`.env.example`, `.env.staging`, and `.env.production` are the Compose templates. `.env` itself stays untracked.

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

Compiled with `PostgresSaver` on `DATABASE_URL`, so an interrupt survives a process restart. `thread_id` is the ticket id (string). Invoke **must** pass `config={"configurable": {"thread_id": "..."}}`.

---

### `app/` — HTTP, Postgres, Qdrant

**`app/main.py`** — process entry

On import:

1. `Base.metadata.create_all(bind=engine)` — create `companies`, `users`, `items`, `documents`, and `widget_keys`
2. Add columns and the one-owner checks when those tables already existed
3. `ensure_collection()` — create Qdrant `resolved_tickets` (errors are printed, not fatal)
4. `_seed_staff()` — insert `FIRST_SUPERUSER` as admin of the OmniResolve company if that email is missing

Then builds `FastAPI(title="OmniResolve")`, allows the local dashboard origin, and mounts `/auth`, `/companies`, `/chat`, `/documents`, `/widget`, `/tickets`, and `/items`.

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

#### `app/models/` — tables

**`app/models/company.py`** — table `companies`

`id`, `name`, `api_key`, `created_at`. The `api_key` is what `POST /chat` uses to pick the tenant.

**`app/models/user.py`** — table `users`

`id`, `email`, `hashed_password`, `is_active`, `company_id`, `role`. `company_id` is null for a personal account (`role` `user`). A company user is `admin` or `staff`.

**`app/models/item.py`** — table `items`

`id`, `ticket_text`, `ticket_type`, `category`, `diagnosis`, `action`, `summary`, `email`, `status`, `timestamp`, `staff_confirmed_repeat`, `csat_score`. Exactly one of `company_id` or `user_id` is set (`ck_items_one_owner`).

**`app/models/document.py`** — table `documents`

PDF metadata. The file lives in object storage (`r2_key`). `status` starts as `processing`. `widget_enabled` stays false until publish. Same one-owner rule as a ticket.

**`app/models/widget_key.py`** — table `widget_keys`

One hashed FAQ key per company or personal account. The plain key is returned only when it is created. `POST /widget/chat` looks up the hash.

**`app/models/__init__.py`**  
Imports the models so `create_all` sees every table.

#### `app/schemas/` — request/response shapes

**`app/schemas/item.py`**  
`ItemCreate` (`ticket_text`, optional `email`). `ItemUpdate` (all optional). `ItemResponse` (persisted row, including `email`, `company_id`, and `user_id`). `ItemSubmitResponse` adds `action_taken`, `action_ok`, `message`, and `messages`.

**`app/schemas/user.py`**  
`UserCreate`, `UserUpdate`, `UserResponse` (never includes the hash).

**`app/schemas/auth.py`**  
`LoginRequest`, `RegisterRequest`, `Token` (`access_token`, optional `company_id`, `api_key`, `role`).

**`app/schemas/__init__.py`**  
Re-exports the public schema classes.

#### `app/crud/` — SQL only

**`app/crud/item.py`**  
`get_item`, `get_items` (id desc), `create_item(**fields)`, `update_item`, `delete_item`.

**`app/crud/users.py`**  
`get_user`, `get_user_by_email`, `get_users`, `authenticate_user`, `create_user` (hashes password), `update_user`, `delete_user`, `invite_staff` (active staff, for callers that already have a password).

**`app/crud/staff_invites.py`**  
`create_pending_staff`, `resend_pending_invite`, `accept_invite`, `promote_to_admin`. The plain invite token is emailed once. The database stores its SHA-256 hash and a 48-hour expiry. `promote_to_admin` writes an `audit_events` row with the actor, the target, and the time.

**`app/crud/user.py`**  
Re-exports `users.py` for the older import path.

**`app/crud/__init__.py`**  
Re-exports item + user helpers. Routers should go through this package.

#### `app/api/` — HTTP routes

**`app/api/deps.py`**  
`get_current_user` — Bearer JWT → `users.id`. `limit_tickets` — rate limiter instance.

**`app/api/auth.py`**  
`POST /auth/register` (personal account), `POST /auth/login`, `GET /auth/me`.

**`app/api/companies.py`**  
`POST /companies/register` is unchanged: it creates the company and its first admin. An admin invites staff with `POST /companies/users/invite` (email only). The email links to `GET /companies/invites/{token}`, which expires after 48 hours. Setting a password activates that account as staff. An expired or used link shows an error and a resend button. An admin can also resend with `POST /companies/users/{id}/resend-invite` while the account is still pending. `POST /companies/users/{id}/promote-admin` changes staff in the same company to admin, stores who did it and when, and returns 400 when the target is already an admin. A staff caller, or a target in another company, gets 403. Ticket and document permission checks are unchanged.

**`app/api/chat.py`**  
`POST /chat`. The company `api_key` chooses the tenant. The body is `message` plus an optional `email`.

**`app/api/documents.py`**  
Upload, list, publish, and unpublish PDFs for the caller's company or personal account. Company upload is admin-only. Also creates and reads the FAQ widget key.

**`app/api/widget.py`**  
`POST /widget/chat`. The FAQ key chooses the owner. The answer is not stored.

**`app/api/tickets.py`**  
Personal intake and listing, plus company actions:

- `POST /tickets/`, `GET /tickets/`, `GET /tickets/{id}` — personal account only
- `POST /tickets/{id}/email` — resume a pause that is waiting for an address
- `POST /tickets/{id}/verify` — customer answers to the generated identity questions. An unclear reply, an unknown email, or a different account email asks again on the same thread
- `POST /tickets/{id}/approve-password-reset` body `{ "approved": bool, "identity_verified": bool }` — company staff, within 15 minutes
- `POST /tickets/{id}/approve-refund` body `{ "approved": bool, "amount": optional }` — company staff
- `POST /tickets/{id}/mark-repeat` — company staff
- `POST /tickets/{id}/mark-helpful` — company staff. The indexed resolution's rating rises by 0.1, capped at 1.0

**`app/api/routes.py`**  
Company `/items` CRUD. A personal account is `403`. `POST /items/` also runs the graph.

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
| `upsert_ticket(id, text, resolution, csat_score=None)` | payload includes `rating`, `reopen_count`, `last_relapse`, and `csat_score` |
| `search_similar(text, top_k=3)` | cosine candidates re-ranked by `0.7 * cosine + 0.3 * rating`. Ratings below 0.3 drop out when any stronger hit exists |
| `mark_resolution_helpful(id)` | add 0.1 to that point's rating, capped at 1.0 |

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

**Postgres `companies`** — one row per tenant. `api_key` selects the company for `POST /chat`.

**Postgres `users`** — personal accounts and company staff. The `.env` admin is seeded onto the OmniResolve company.

**Postgres `items`** — one row per ticket. A row is owned by `company_id` or `user_id`.

**Postgres `documents`** — PDF versions. Publish sets `widget_enabled` for the FAQ widget.

**Postgres `widget_keys`** — hashed FAQ keys. The company `api_key` is not stored here.

**Qdrant `resolved_tickets`** — one vector per **resolved** ticket. Payload includes `ticket_id`, `ticket_text`, and `resolution`.

Graph checkpoints are in Postgres (`PostgresSaver`). A paused refund or a missing-email ask can resume after a restart. If that checkpoint is already gone, an approved refund still calls `post_refund`, and a rejected one starts a new run with `skip_billing=True`.

---

## Tests

```bash
.venv/bin/python -m pytest tests/test_ticket_paths.py tests/test_companies.py tests/test_documents.py tests/test_register.py -q
```

`test_ticket_paths.py` covers billing pause, triage save, refund approval and rejection, knowledge-base context, and Qdrant upsert/search. `test_companies.py` covers company registration and staff. `test_documents.py` covers PDF upload, publish, and the FAQ key. `test_register.py` covers a personal account and the document prompt.
