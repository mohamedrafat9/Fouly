# Running and testing Uniboot AI

This guide covers setup, tests, and current limitations. Academic data sources
and import rules are in [academic-data.md](academic-data.md); the original
architecture review is in [audit.md](audit.md).

## Status

| Stage | Scope | State |
|---|---|---|
| 1 | Academic schema, ingesters, stable occurrence identity, reconciliation | Implemented and tested against a scratch DB |
| 2 | Document extraction (PDF/DOCX/TXT/HTML/URL), chunking, embeddings, Qdrant index | Implemented; verified with the offline providers |
| 3 | Auth, conversations/messages, SSE chat, structured + document + hybrid routing | Implemented and tested with the offline providers |
| 4 | React chat UI: streaming, history, citations, status badges, errors, mobile | Implemented; typechecked and production-built |
| 5 | End-to-end validation | Offline end-to-end run complete; live LLM/embeddings and a live Qdrant server are **not** verified |
| 6 | Handover (this document, env example, API/ingestion docs) | Complete |

Academic source files and instructor names are not stored in this repository.

## Setup

Prerequisites: Python 3.12, Node 20.19+/22.12+, Docker (for Postgres and
Qdrant). Ports used on this machine: Postgres **5435**, Qdrant **6335/6336**,
API **8000**, frontend **5173**.

```bash
cp .env.example .env
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
# set POSTGRES_PASSWORD, and LLM/EMBEDDING keys if you want live generation

docker compose up -d postgres qdrant

cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,extraction]"
alembic upgrade head
uvicorn uniboot.main:create_app --factory --reload --app-dir src
```

```bash
cd frontend
npm install
npm run dev
```

Health: `GET /api/v1/health` (liveness) and `GET /api/v1/health/ready`
(Postgres + Qdrant; returns 503 if either is down). OpenAPI is at `/docs`.

### Offline development without keys

The backend ships two deterministic development providers so the pipeline can
be exercised without credentials:

```env
EMBEDDING_PROVIDER=hashing        # token-hash vectors, not semantic
LLM_PROVIDER=dev-extractive       # quotes retrieved rows, never invents facts
QDRANT_LOCAL_PATH=/tmp/uniboot-qdrant   # embedded Qdrant, no server needed
```

Answers built this way are labelled by mode in the UI and are **not** a
language model. Use the default `openai-compatible` providers for real answers.

## Architecture

```
React + Vite  ── REST + SSE ──▶  FastAPI
                                   ├─ api/routes: health · auth · conversations ·
                                   │              chat · documents
                                   ├─ academic/:  schema, parsers, ingesters
                                   ├─ rag/:       extract → chunk → embed →
                                   │              Qdrant + FTS → hybrid merge →
                                   │              prompt → stream
                                   └─ chat/:      users, conversations, messages
                                        │                   │
                                   PostgreSQL            Qdrant
                                   facts + chunks        chunk vectors
                                   conversations         (index only)
```

Design rules kept from the audit:

- Structured facts are answered by SQL, never by vector similarity.
- Long-form text is chunked into PostgreSQL; vectors live in Qdrant keyed by
  chunk UUID, so re-indexing is idempotent. Postgres is the system of record.
- Retrieved context is passed to an external chat-completions endpoint; no
  local inference. Citations are persisted with the assistant message.
- One API process, one database, one collection; no queues or agent frameworks.

### Query routing

| Query | Path | Mode |
|---|---|---|
| Exam/project/date questions | SQL over `assessments` | `structured` |
| Timetable questions | SQL over `sections`/`section_meetings` | `structured` |
| Course/code questions | SQL over `courses` | `structured` |
| Regulation/policy/document questions | Qdrant + Postgres FTS, fused with RRF | `document` |
| Both kinds of evidence | both | `mixed` |
| Too short to interpret | none | `clarification` |
| Nothing reliable found | none | `unsupported` |

Course resolution is exact: the longest reviewed Arabic alias contained in the
question wins; equal-length matches for different courses resolve to no course
rather than guessing. Unmatched questions are never mapped to an arbitrary
course.

### Relevance gate

Fused results are only used when the text actually supports the question. A
short question must share all of its content terms with a chunk; longer
questions need at least two. Arabic question framing words (`ماذا`, `تقول`,
`اشرح`, …) are ignored, and the definite article is stripped before comparison
so `المتطلبات` matches `متطلبات`. A semantic-only match (no shared words) must
score at least `max(SIMILARITY_THRESHOLD, 0.45)`; this keeps off-topic
questions from being answered out of an unrelated passage. When nothing passes,
the reply is `unsupported` rather than a guess.

## Data model added in this phase

- `document_chunks` — one row per chunk: original `content`, normalized
  `search_text` (GIN-indexed with `to_tsvector('simple', ...)`), page, locator,
  chunk index, embedding model/time.
- `users` — email + SHA-256 of the bearer API key (the key is shown once).
  No roles in v1; isolation is `conversation.user_id`.
- `conversations`, `messages` — messages store `role`, `content`, `citations`
  (JSONB), `retrieval_mode`, `status` (`complete`/`partial`).

Migration chain: `7eb1c7153709 → c4a9e21b6f07 → 3f2a9c1d4e70 → a1b2c3d4e5f6`.

> **Approval gate:** `3f2a9c1d4e70` (stable event identity) and `a1b2c3d4e5f6`
> (chat + chunks) are prepared and verified on a disposable database. Applying
> them to a shared/persistent database still needs explicit approval. Run
> `scripts/preflight_event_identity.sql` first on any database that already has
> assessment rows.

## Ingestion

Supported: PDF, DOCX, TXT, Markdown/CSV/JSON, HTML, and http(s) URLs. Uploads
are capped by `MAX_UPLOAD_BYTES` (default 10 MB); URLs by 25 MB. Identical bytes
for the same `source_uri` are a no-op. Changed bytes supersede the previous
document row; its PostgreSQL chunks stay for history, its vectors are removed.

```bash
cd backend

# create a user and print the API key once
python -m uniboot.cli create-user --email dev@example.com --display-name Dev

# local file, owned by that user (visible only to them)
python -m uniboot.cli ingest --path "/path/to/regulation.pdf" \
  --document-type academic_regulation --owner-email dev@example.com

# shared knowledge: omit --owner-email
python -m uniboot.cli ingest --url "https://example.edu/page" --document-type knowledge

# re-extract and re-embed even if the bytes are unchanged
python -m uniboot.cli ingest --path "/path/to/file.pdf" --force
```

Via HTTP: `POST /api/v1/documents` (multipart `file`) and
`POST /api/v1/documents/url` with `{"url", "title", "document_type"}`. Both
return the document id, page/chunk/vector counts, and whether it was created or
skipped. `DELETE /api/v1/documents/{id}` removes the uploader's document, its
chunks and its vectors.

Academic data uses its own importers, separate from document ingestion:

```bash
python -m uniboot.academic.sources.schedule_sheet --csv ... --regulation ...
python -m uniboot.academic.sources.timeline --text ... --term 2026-2027-fall
python -m uniboot.academic.sources.regulation --pdf ... --out var/reports/...
```

### Arabic PDF text

Word-generated PDFs sometimes store Arabic in visual order (characters and
words reversed) and in presentation forms. Extraction normalizes presentation
forms, repairs the recoverable visual-order cases using the positional forms
(initial/medial/final) embedded in the code points, and drops lines repeated on
most pages (running headers). Residual limitations are listed below.

## API

All endpoints are under `/api/v1` unless noted. Authenticated endpoints require
`Authorization: Bearer <api_key>`. Errors share one shape:

```json
{ "error": { "code": "invalid_request", "message": "...", "details": {} } }
```

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | liveness; no dependencies |
| GET | `/health/ready` | Postgres + Qdrant; 503 when not ready |
| POST | `/auth/users` | `{email, display_name?}` → user + `api_key` (shown once) |
| GET | `/auth/me` | current user |
| GET | `/conversations` | user's conversations, newest first |
| POST | `/conversations` | `{title?}` |
| GET | `/conversations/{id}` | conversation + messages + citations |
| PATCH | `/conversations/{id}` | `{title}` |
| DELETE | `/conversations/{id}` | 204 |
| POST | `/chat` | `{message, conversation_id?}` → SSE stream |
| GET | `/documents` | user's + shared current documents, with chunk counts |
| POST | `/documents` | multipart upload |
| POST | `/documents/url` | ingest an http(s) document |
| DELETE | `/documents/{id}` | uploader only |

### Chat stream

`POST /api/v1/chat` returns `text/event-stream`:

```
event: meta      {"conversation_id", "user_message_id", "mode", "confidence"}
event: token     {"text": "..."}          (repeated)
event: citations {"citations": [...]}
event: done      {"message_id", "status": "complete" | "partial"}
```

Citation kinds: `structured` (SQL row; includes `verification_status`,
`occurrence_id`, source document and locator), `document` (chunk; includes
`document_id`, `chunk_id`, page/locator and a quote), and `status` (a note,
e.g. the vector store was unavailable). The assistant message and citations are
persisted before `done`; `partial` means the LLM provider failed mid-answer and
the fallback text was stored.

Verification statuses are preserved verbatim: `confirmed`, `tentative`,
`unscheduled`, `needs_review`. The UI marks `tentative` and `needs_review`
citations and never presents a derived date as explicit.

## Tests and checks

With a disposable PostgreSQL database:

```bash
createdb uniboot_scratch
cd backend
UNIBOOT_TEST_DATABASE_URL=postgresql+asyncpg://localhost/uniboot_scratch pytest -q
```

Without a database (unit + API logic that does not need one):

```bash
pytest -q          # 126 passed, 18 skipped
```

Also run and clean:

```bash
ruff check . && ruff format --check .
cd ../frontend && npm run build     # tsc --noEmit + vite build
alembic check                       # no new upgrade operations
```

Verified on a fresh PostgreSQL 16 scratch database: full upgrade,
downgrade to `c4a9e21b6f07`, re-upgrade, `alembic check` clean. The timeline
ingester was run twice: 11 inserted, then `11 = 0 + 0 + 11 + 0 + 0 + 0`, no
duplicates, both Robotics occurrences present. The regulation PDF (45 pages)
was ingested to 145 chunks; lexical, semantic (hashing) and hybrid retrieval
returned citations for Arabic questions. The HTTP smoke flow exercised
registration, structured chat, citation events, conversation isolation (403),
document upload/list/delete and readiness.

> The scratch-database tests truncate every table before each test. Re-run the
> real-document ingest before a manual real-data smoke test; otherwise the
> document path correctly reports `unsupported` because nothing is left to
> retrieve.

## Known limitations / unverified

- **No live LLM or embedding provider was exercised.** `LLM_API_KEY` and
  `EMBEDDING_API_KEY` are empty in `backend/.env`. All generation tests used
  `dev-extractive`; all retrieval tests used the non-semantic `hashing`
  embeddings and an embedded Qdrant directory. Quality with a real embedding
  model and a real LLM is therefore **not measured**.
- **No live Qdrant server was exercised.** Docker is not running on this
  machine. The compose file pins Qdrant `v1.14.1` while the client is `1.19.0`;
  run a smoke test after starting the server and bump the image if the client
  warns about compatibility.
- **Arabic PDF extraction is heuristic.** Positional forms and the common-word
  fallback repair most lines, but a few lam-alef ligatures (`األكاديمي` vs
  `الأكاديمي`) and some Arabic-Indic numbers (`١٤٤`/`٤٤١`) remain imperfect.
  Retrieval still finds the surrounding text; verify extracted numbers against
  the source before quoting them.
- **Browser UI was not automated.** The frontend is typechecked and built, and
  its API calls match the smoke-tested backend contract, but no browser driver
  was available to click through it.
- **The identity migration `3f2a9c1d4e70` is still not applied to any
  persistent database.** It is verified on scratch only.
- **Registration is open by default** (`ALLOW_REGISTRATION=true`). Set it to
  `false` and create users with the CLI for a closed deployment. API keys are
  long-lived; rotation and expiry are not implemented.
- **No rate limiting, file virus scanning or per-user storage quotas.** Uploads
  are validated by size and type, then extracted in-process.
- **Background work is synchronous in the request.** Ingestion embeds chunks
  before responding; large PDFs make the upload request long. A job queue is
  intentionally out of scope for v1.
- **Conversation titles** are the first 80 characters of the first message;
  no summarization is performed.
- **`alembic check` currently matches metadata**, including the GIN expression
  index. Re-run it after any model change.
- **The frontend stores the API key in `localStorage`.** Acceptable for a
  local/trusted deployment; use an httpOnly session if this is exposed publicly.

## Next steps

1. Set real `LLM_API_KEY` / `EMBEDDING_API_KEY`, start Qdrant via Docker, and
   re-ingest with `--force` so vectors match the embedding model.
2. Apply migrations to the target database after reviewing
   `scripts/preflight_event_identity.sql`, with explicit approval.
3. Evaluate retrieval/answer quality on a small Arabic question set and record
   failures; tune `TOP_K`, `SIMILARITY_THRESHOLD`, chunk size and the prompt.
4. Add API-key rotation and (if public) rate limiting and secure session
   storage.
5. Browser-test the UI on desktop and mobile, including a failed-request path.
