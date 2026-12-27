# OmniResolve project map

OmniResolve is a FastAPI service that runs a LangGraph agent on a support ticket, saves the result in Postgres, and stores resolved tickets in Qdrant so later tickets can reuse them.

```
omniresolve/
├── .env                          settings (database, Qdrant, JWT, staff login)
├── .gitignore
├── README.md
├── pytest.ini                    puts the project root on Python's path
├── requirements.txt
├── sql_app.db                    leftover SQLite file; the app uses Postgres
├── PROJECT_TREE.md               this file
├── agent/                        LangGraph only — no HTTP, no database
│   ├── __init__.py
│   ├── state.py
│   ├── supervisor.py
│   ├── nodes.py
│   └── graph.py
├── app/                          HTTP, database, auth, and the glue to the graph
│   ├── __init__.py               empty package marker
│   ├── main.py
│   ├── api/
│   │   ├── __init__.py           empty
│   │   ├── auth.py
│   │   ├── deps.py
│   │   ├── routes.py
│   │   └── tickets.py
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py
│   │   ├── rate_limit.py
│   │   └── security.py
│   ├── crud/
│   │   ├── __init__.py
│   │   ├── item.py
│   │   ├── user.py
│   │   └── users.py
│   ├── db/
│   │   ├── __init__.py
│   │   ├── base.py
│   │   └── session.py
│   ├── models/
│   │   ├── __init__.py
│   │   ├── item.py
│   │   └── user.py
│   ├── schemas/
│   │   ├── __init__.py
│   │   ├── auth.py
│   │   ├── item.py
│   │   └── user.py
│   └── services/
│       ├── __init__.py
│       ├── qdrant_service.py
│       └── ticket_processing.py
└── tests/
    └── test_ticket_paths.py
```

The graph always starts the same way: `START → supervisor → knowledge_base`, then either billing or triage. Billing pauses for a staff refund decision. Triage diagnoses, acts, reflects (up to 3 times), then writes a summary.

## agent/

`agent/__init__.py` marks the package. It has no functions. The API reaches the agent only through `agent.graph.graph`.

### agent/state.py

Shared data that every node reads and writes.

| Name | What it does |
|---|---|
| `TicketType` | Enum: `BILLING` or `TRIAGE`. |
| `TriageCategory` | Enum: `LOGIN`, `PAYMENT`, `ACCOUNT`, `BUG`, `OTHER`. |
| `_first_token` | Takes the first word of the model's reply and strips it down to `A–Z` and `_`. |
| `parse_enum` | Maps a messy model reply onto one allowed label, or the default. |
| `parse_ticket_type` | Same, limited to `BILLING` / `TRIAGE`. Default is `TRIAGE`. |
| `parse_triage_category` | Same, limited to the five categories. Default is `OTHER`. |
| `parse_action` | Keeps a short verb phrase: first line, drop a short label before `:`, cap at 6 words and 80 characters. |
| `TicketState` | The graph state: ticket text, type, category, diagnosis, action, reflection, retry count, knowledge-base text, refund fields, tool result, and the message list. |
| `TicketState._coerce_ticket_type` | Validator that runs `parse_ticket_type` before the field is stored. |
| `TicketState._coerce_category` | Validator that runs `parse_triage_category`. |
| `TicketState._coerce_action` | Validator that runs `parse_action`. |

### agent/supervisor.py

| Name | What it does |
|---|---|
| `supervisor_node` | Asks Ollama (`llama3.2:3b`) to label the ticket `BILLING` or `TRIAGE`, then stores `parse_ticket_type` of that reply. |

### agent/nodes.py

The work nodes, plus the fake tools. `llm` is `ChatOllama(model="llama3.2:3b")`. `TOOL_LOG` is an in-memory list of every tool call.

| Name | What it does |
|---|---|
| `extract_email` | Finds the first email in the ticket, or returns `user@example.com`. |
| `extract_amount` | Finds the first number (optional `$`) and returns it as a float, or `0.0`. |
| `reset_password` | Pretends to email a password reset and appends the call to `TOOL_LOG`. |
| `post_refund` | Pretends to post a refund for a ticket id and amount, and logs it. Runs only after staff approval. |
| `_search_similar` | Calls Qdrant from inside the function so importing `nodes` does not cycle with `app.services`. |
| `_tool_message` | Builds an `AIMessage` that records `Tool call name(args) -> result`. |
| `knowledge_base_node` | Searches the 3 most similar resolved tickets, skipping this ticket's own id, and stores them as `kb_context`. A search failure becomes an empty context. |
| `triage_node` | Asks the model for one of `LOGIN`, `PAYMENT`, `ACCOUNT`, `BUG`, `OTHER`. |
| `diagnosis_node` | Asks for a one- or two-sentence root cause. Includes past tickets when `kb_context` exists, and the last failed attempt when this is a retry. |
| `action_taken_node` | Asks for a 2–6 word action. If the category is `LOGIN` or the phrase mentions password/reset, it calls `reset_password` and forces the action to `reset password`. |
| `reflection_node` | Asks YES or NO whether the action fixes the issue. `YES` sets `action_ok`. Increments `retry_count` and stores the verdict. |
| `billing_node` | Asks for a short billing action, extracts the dollar amount, and records that staff approval is still required. Does not post the refund. |
| `refund_approval_node` | Calls LangGraph `interrupt` with the amount and proposed action. The graph pauses until staff resume it with `{approved: true/false}`. A rejection sets `skip_billing`. |
| `refund_node` | Calls `post_refund`, sets `action_taken` to `post refund` and `action_ok` to true. |
| `massages_node` | Asks for one summary sentence and appends it as a message. The graph node name is `messages_node`; the function is spelled `massages_node`. |

### agent/graph.py

Wires the nodes and compiles the graph with an in-memory checkpointer. `thread_id` is the ticket id, so a paused refund can be resumed later.

| Name | What it does |
|---|---|
| `route_after_reflection` | Goes to `done` when `action_ok` is true or retries have hit 3. Otherwise sends the ticket back to diagnosis. |
| `route_from_supervisor` | After the knowledge base: `skip_billing` goes to diagnosis, `BILLING` goes to billing, everything else goes to triage. |
| `route_after_approval` | Approved refunds go to `refund`. Rejected refunds go to `diagnosis`. |

Edges: `supervisor → knowledge_base → (triage | billing | diagnosis)`. Triage continues `diagnosis → action_taken → reflection → (diagnosis again | messages_node → END)`. Billing continues `refund_approval → (refund → messages_node | diagnosis)`. Running the file directly invokes the graph on `"I Was debited twice"`.

## app/

### app/main.py

Starts the API. On import it creates tables, tries to create the Qdrant collection, and seeds the staff user. A down Postgres server stops Uvicorn here. A down Qdrant server is logged and skipped.

| Name | What it does |
|---|---|
| `_seed_staff` | If `FIRST_SUPERUSER` / `STAFF_EMAIL` is set and that email is not already in `users`, inserts the staff account. |

Then it builds `app = FastAPI(title="OmniResolve")` and mounts the auth, ticket, and item routers.

### app/core/config.py

| Name | What it does |
|---|---|
| `Settings` | Pydantic settings loaded from `.env`: Postgres URL, Qdrant URL and collection `resolved_tickets`, embedding model names, OpenAI key, JWT secret/algorithm/expiry (60 minutes), staff email and password aliases, ticket rate limit of 10 requests per 60 seconds. |
| `Settings.staff_email` | Alias for `first_superuser`. |
| `Settings.staff_password` | Alias for `first_superuser_password`. |

`settings = Settings()` is the singleton the rest of the app imports.

### app/core/security.py

| Name | What it does |
|---|---|
| `hash_password` | bcrypt-hashes a password before it is stored. |
| `verify_password` | Returns true when the plain password matches the stored hash. |
| `create_access_token` | Builds an HS256 JWT whose `sub` is the user id and whose `exp` is now plus 60 minutes. |
| `decode_access_token` | Verifies and decodes a JWT. Raises if it is invalid or expired. |

### app/core/rate_limit.py

| Name | What it does |
|---|---|
| `RateLimiter` | In-memory sliding window keyed by client IP. |
| `RateLimiter.__call__` | Drops hits older than the window. Raises HTTP 429 when the IP is already at the limit, then records this hit. |

`app/api/deps.py` builds one limiter as `limit_tickets` (10 per 60 seconds) and attaches it to `POST /tickets/`.

### app/db/base.py

`Base = declarative_base()`. Every model inherits from it. There are no functions. `main.py` calls `Base.metadata.create_all()` at startup. There is no Alembic.

### app/db/session.py

| Name | What it does |
|---|---|
| `get_db` | Opens one SQLAlchemy session for a request and closes it when the request ends. |

Also creates `engine` from `settings.database_url` and `SessionLocal`. SQLite gets `check_same_thread=False`. Postgres gets `pool_pre_ping`.

### app/models/item.py

`Item` is the `items` table: `id`, `ticket_text`, `ticket_type`, `category`, `diagnosis`, `action`, `summary`, `status`, `timestamp`. No methods.

### app/models/user.py

`User` is the `users` table: `id`, `email`, `hashed_password`, `is_active`. No methods.

### app/models/__init__.py

Re-exports `Base`, `Item`, and `User` so importing models registers both tables.

### app/schemas/auth.py

| Name | What it does |
|---|---|
| `LoginRequest` | Body of `POST /auth/login`: email and password. |
| `Token` | Response: `access_token` and `token_type="bearer"`. |

### app/schemas/item.py

| Name | What it does |
|---|---|
| `ItemBase` | Shared ticket fields with length limits. Extra fields are rejected. |
| `ItemCreate` | Body of ticket submit: only `ticket_text` (1–5000 characters). |
| `ItemCreate.coerce_ticket_text` | Accepts a raw string, or a one-key object whose key is the ticket text, and turns it into `{ticket_text: ...}`. |
| `ItemUpdate` | Body of `PATCH /items/{id}`. Every field is optional. |
| `ItemResponse` | Ticket returned by list and get, including `id`. Reads from the SQLAlchemy row. |
| `ItemSubmitResponse` | Submit response: the saved ticket plus `action_taken`, `action_ok`, and `messages`. Extra graph fields are ignored. |

### app/schemas/user.py

| Name | What it does |
|---|---|
| `UserCreate` | Email and password (8–100 characters) for creating a staff user. |
| `UserUpdate` | Optional email, password, and `is_active`. |
| `UserResponse` | `id`, `email`, `is_active`. The password hash is never included. |

### app/crud/item.py

| Name | What it does |
|---|---|
| `get_item` | Load one ticket by id, or `None`. |
| `get_items` | Newest tickets first, with `skip` and `limit`. |
| `create_item` | Insert an `Item` from keyword fields, commit, and return it. |
| `update_item` | Apply only the fields that were sent on `ItemUpdate`. |
| `delete_item` | Delete the row and commit. |

### app/crud/users.py

| Name | What it does |
|---|---|
| `get_user` | Load a staff user by id. |
| `get_user_by_email` | Load by lowercased email. |
| `get_users` | Page of users. |
| `authenticate_user` | Return the user when the email exists, the account is active, and the password matches. Otherwise `None`. |
| `create_user` | Store the email lowercased and the password hashed. |
| `update_user` | Apply optional email, password, and `is_active`. A new password is hashed. |
| `delete_user` | Delete the user and commit. |

### app/crud/user.py

No functions of its own. It re-exports the functions from `users.py` so older imports of `app.crud.user` still work.

### app/crud/__init__.py

Re-exports both item and user functions. Routers import `from app import crud`.

### app/api/deps.py

| Name | What it does |
|---|---|
| `get_current_user` | Reads the Bearer token, decodes it, loads the user id from `sub`, and returns that active user. Missing, bad, or inactive credentials raise 401. |

`limit_tickets` is the rate limiter instance described above. `bearer_scheme` is the optional HTTP Bearer extractor.

### app/api/auth.py

| Name | What it does |
|---|---|
| `login` | `POST /auth/login`. No token required. Checks email and password, then returns a JWT. Wrong credentials are 401. |
| `read_me` | `GET /auth/me`. Requires a Bearer token and returns the current staff user. |

### app/api/tickets.py

Public ticket routes, plus the staff refund gate.

| Name | What it does |
|---|---|
| `RefundApprovalRequest` | Body `{approved: bool}` for the approval route. |
| `submit_ticket` | `POST /tickets/`. Rate-limited. Calls `process_ticket_text`. Returns 201. |
| `list_tickets` | `GET /tickets/`. Pages tickets, newest first. |
| `approve_refund` | `POST /tickets/{id}/approve-refund`. Requires a staff JWT. Calls `approve_or_reject_refund`. |
| `read_ticket` | `GET /tickets/{id}`. 404 when the id is missing. |

### app/api/routes.py

Staff CRUD under `/items`. Every route requires a JWT.

| Name | What it does |
|---|---|
| `create_item` | `POST /items/`. Same graph path as `POST /tickets/`. |
| `read_items` | `GET /items/`. |
| `read_item` | `GET /items/{id}`. 404 if missing. |
| `update_item` | `PATCH /items/{id}`. Writes the fields in the body. Does not rerun the graph. |
| `delete_item` | `DELETE /items/{id}`. Returns 204. |

### app/services/qdrant_service.py

Vector store for resolved tickets. Collection name comes from settings (`resolved_tickets`). Embeddings try sentence-transformers, then OpenAI `text-embedding-3-small` (384 dimensions) if a key is set, then Ollama `nomic-embed-text`, then a hash vector.

| Name | What it does |
|---|---|
| `get_client` | Returns the shared Qdrant client. `:memory:` builds an in-memory client; any other URL connects to that server. Creates the collection on first use. |
| `ensure_collection` | Creates the collection with cosine distance if it is missing. Vector size matches the embedder. |
| `_collection_exists` | Uses `collection_exists` when the client has it, otherwise scans `get_collections()`. |
| `_embedding_size` | Embeds a probe string once and caches that length. |
| `embed_text` | Returns the first embedder that works. Tests can force the hash via `_force_hash`. |
| `_sentence_transformer_embed` | Loads `settings.embedding_model` (`all-MiniLM-L6-v2`) and returns a normalized vector. Returns `None` if torch or the model is unavailable. |
| `_openai_embed` | Calls OpenAI when `openai_api_key` is set. Returns `None` on failure. |
| `_ollama_embed` | Calls the local Ollama embedding model. Returns `None` on failure. |
| `_hash_embed` | Builds a unit-length vector from SHA-256 of the text. Used in tests and when no embedder is installed. |
| `upsert_ticket` | Embeds `ticket_text` and upserts a point whose id is the ticket id, with payload `ticket_id`, `ticket_text`, and `resolution`. |
| `search_similar` | Embeds the query and calls `query_points`. Drops the current ticket id when asked, and returns up to `top_k` hits with score. |

### app/services/ticket_processing.py

Routers call this module. It is the only place that both runs the graph and writes the `items` row.

| Name | What it does |
|---|---|
| `_text` | Turns a value into a stripped string, cuts it to `max_length`, and returns `None` when it is empty. |
| `_message_content` | Pulls `.content` off a LangChain message, or `content` out of a dict, or stringifies the value. |
| `graph_response` | Copies the graph result into JSON. Messages become `{type, content}`. A LangGraph `__interrupt__` is moved to `pending_interrupt`. |
| `_is_interrupted` | True when the result still contains `__interrupt__`. |
| `_sync_item` | Copies `ticket_type`, `category`, `diagnosis`, `action_taken` (stored as `item.action`), and the last message (stored as `summary`) onto the row, sets `status`, commits, and refreshes. |
| `_resolution_text` | Joins diagnosis, action, and summary for the Qdrant payload. Falls back to the action, then to `"resolved"`. |
| `_index_resolved` | If status is `resolved`, calls `upsert_ticket`. Any Qdrant error is swallowed because Postgres is already committed. |
| `_payload` | Merges the JSON graph result with the saved row fields (`id`, text, type, category, diagnosis, action, summary, status, timestamp). |
| `process_ticket_text` | Inserts the ticket as `PENDING` / `processing`, invokes the graph with `thread_id` equal to that id, then: an interrupt becomes `pending_approval` (type `BILLING` if the graph left it blank) and is not indexed; a finished run with no type raises 502; `action_ok` becomes `resolved` and is indexed; otherwise the status stays `open`. |
| `approve_or_reject_refund` | Loads the ticket (404 if missing, 400 unless status is `pending_approval`). If the checkpoint is still waiting, resumes it with `Command(resume={"approved": ...})`. If the checkpoint is gone and the refund was approved, calls `post_refund` directly. If it was rejected, starts a new graph run with `skip_billing=True` on thread `{id}-reject`, which skips billing and goes to diagnosis. A new interrupt stays `pending_approval`. Otherwise the row is `resolved` or `open`, and resolved rows are indexed. |

### app/services/__init__.py

Re-exports `process_ticket_text` and `approve_or_reject_refund`.

## tests/test_ticket_paths.py

Uses an in-memory SQLite database and a fake Ollama. Qdrant search and upsert are patched except in the last test.

| Name | What it does |
|---|---|
| `_fake_invoke` | Scripted model: debit/refund/invoice/charged → `BILLING`, otherwise `TRIAGE`; category → `LOGIN`; reflection → `YES`; summary → `Ticket handled.`; diagnosis is a fixed sentence; any other prompt returns `reset password`. |
| `db` | Fixture: empty SQLite session with the real tables. |
| `stub_qdrant` | Autouse fixture: search returns nothing, upsert is a mock. |
| `clear_tool_log` | Autouse fixture: empties `TOOL_LOG` around each test. |
| `test_billing_ticket_pauses_for_refund_approval` | A double-debit ticket stops at `pending_approval`. `post_refund` is not called and Qdrant is not written. |
| `test_triage_ticket_is_saved` | A login ticket is saved as `TRIAGE` / `resolved`, `reset_password` runs, and Qdrant upsert is called once. |
| `test_approved_refund_posts_and_resolves` | Approving the paused ticket posts the refund, sets `action_ok`, status `resolved`, and upserts. |
| `test_rejected_refund_routes_back_to_diagnosis` | Rejecting does not post a refund and the result contains a diagnosis plus a "Refund rejected" message. |
| `test_knowledge_base_appends_similar_tickets_before_diagnosis` | A fake past ticket is injected into the diagnosis prompt. |
| `test_qdrant_upsert_and_search_in_memory` | Real in-memory Qdrant with the hash embedder: upsert one ticket, search, and get that ticket back. |

## Root files

`README.md` is the project write-up. `requirements.txt` lists FastAPI, LangGraph, SQLAlchemy, Qdrant, and the other libraries. `pytest.ini` sets `pythonpath = .` so `import app` and `import agent` work. `.env` supplies `DATABASE_URL`, `QDRANT_URL`, the JWT secret, and the staff email and password. `sql_app.db` is an old SQLite database the running app does not use.
