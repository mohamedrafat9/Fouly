# Uniboot AI

An AI-powered academic assistant: students ask questions about their
department, courses, lectures, study materials, schedules and exams, and get
answers grounded in academic documents — with citations and follow-up context.

> The academic assistant, document search, chat history and web interface are
> implemented. Answers use academic data and ingested documents, with citations.
> Local checks use the offline providers; live LLM and embedding providers have
> not been tested yet. See [docs/handover.md](docs/handover.md) for setup and
> known limitations, and [docs/academic-data.md](docs/academic-data.md) for the
> data sources.

---

## Why this architecture

The design is derived from a source-level audit of existing projects, not from
assumptions:

| Source | What was taken | What was left behind |
|---|---|---|
| **Legacy prototype** (read-only review) | Academic vocabulary only: programs, sections, lecture/lab kinds, weekdays | Streamlit UI, agent framework, spreadsheet-only lookups and all of its data |
| **`lo`** (RAG service) | Ingestion, chunking, embeddings, Qdrant retrieval, reranking, citations, SSE streaming, evaluation | Single-turn-only pipeline, no auth |
| **SupportIQ** | Upload validation, safe storage, DOCX/PDF extraction | Unwired vector code, ticket domain |
| **PulseFlow-AI** | JWT/Argon2 auth, React/Vite conventions, Docker patterns | Ticketing domain, Ollama, Streamlit |
| **ai_agents** | Multi-provider factory pattern | LangChain-heavy app surface |

`lo`'s suite was executed on Python 3.12 in an isolated environment: **91 tests
passed**. Its components are the primary reuse target.

---

## Architecture

```
React + Vite (chat UI)
        │  REST + SSE
        ▼
FastAPI  ──  api/routes/    health · auth · conversations · chat · documents
        ──  academic/      departments · programs · courses · sections ·
        │                  meetings · assessments · provenance
        ──  rag/           extract · chunk · embed · hybrid retrieve ·
        │                  route · prompt · stream
        ──  chat/          users · conversations · messages (auth + isolation)
        ──  core/          config · logging · errors
        │                         │
   PostgreSQL                  Qdrant
   programs, courses,          chunk vectors only,
   sections, meetings,         keyed by chunk UUID
   assessments, documents,
   chunks, conversations
```

Design rules:

- **One API process, one database, one vector collection.** No microservices,
  queues or agent frameworks in v1.
- **Relational facts stay in SQL.** "When is the exam?" is a query, not a
  similarity search. Regulations, announcements and policies are chunked and
  retrieved from Qdrant, fused with PostgreSQL full-text search.
- **Structured facts and documents are separate.** `courses`, `sections`,
  `meetings` and `assessments` hold facts; `documents` + `document_scopes` hold
  provenance and unstructured content; `document_chunks` is the system of
  record for text and Qdrant is only an index keyed by chunk UUID.
- **API-based inference only.** No local LLM or Torch dependency; the target
  machine is an 8 GB M2.
- **Citations are persisted with messages**, so history replays without
  re-querying the vector store.

---

## Repository layout

```
uniboot-ai/
├── backend/
│   ├── src/uniboot/
│   │   ├── main.py              # app factory, lifespan, middleware, errors
│   │   ├── cli.py               # create-user · ingest · list-documents
│   │   ├── api/routes/          # health · auth · conversations · chat · documents
│   │   ├── academic/            # models + per-source ingesters
│   │   ├── rag/                 # extract · chunk · text · embeddings ·
│   │   │                        # vector store · retrieval · routing · answer
│   │   ├── chat/                # user/conversation/message models + auth
│   │   ├── core/                # settings, logging, exceptions
│   │   └── db/                  # async engine, declarative base
│   ├── alembic/                 # migrations
│   ├── scripts/                 # preflight SQL for the identity migration
│   ├── tests/                   # unit + opt-in PostgreSQL integration tests
│   ├── alembic.ini
│   ├── pyproject.toml
│   ├── Dockerfile
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── App.tsx
│   │   ├── api/client.ts        # REST + SSE stream parser
│   │   ├── types.ts
│   │   └── components/          # AuthScreen, Sidebar, MessageList, Composer
│   ├── package.json
│   └── .env.example
├── docs/audit.md                # evidence, reuse, architecture, risks
├── docs/academic-data.md        # sources, schema decisions, open questions
├── docs/handover.md             # setup, API, ingestion, verified vs unverified
├── docker-compose.yml           # postgres + qdrant + api
├── .env.example
└── README.md
```

---

## Prerequisites

- Python **3.12**
- Node **20.19+** or **22.12+**
- Docker Desktop (for Postgres and Qdrant)

Ports are chosen to avoid existing projects on this machine: Postgres **5435**,
Qdrant **6335/6336**, API **8000**, frontend **5173**.

---

## Run it

### 1. Configuration

```bash
cp .env.example .env
cp backend/.env.example backend/.env
cp frontend/.env.example frontend/.env
```

Set `POSTGRES_PASSWORD` in `.env`, and your provider keys in `backend/.env`
(`LLM_API_KEY`, `EMBEDDING_API_KEY`). Never commit these files.

### 2. Infrastructure

```bash
docker compose up -d postgres qdrant
```

### 3. Backend

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,extraction]"
alembic upgrade head
uvicorn uniboot.main:create_app --factory --reload --app-dir src
```

- Liveness: http://localhost:8000/api/v1/health
- Readiness: http://localhost:8000/api/v1/health/ready
- OpenAPI: http://localhost:8000/docs

Readiness returns `503` until Postgres and Qdrant are reachable — expected
before step 2.

### 4. Import academic data

Academic facts are imported from local source files; no academic data is
committed to this repository.

```bash
cd backend
# timetable (level 4, first semester)
python -m uniboot.academic.sources.schedule_sheet \
  --csv /path/to/tab-export.csv \
  --regulation /path/to/regulation.pdf \
  --report var/reports/schedule.json

# project and final-exam announcement
python -m uniboot.academic.sources.timeline \
  --text "/path/to/projects timeline and final exams.txt" \
  --term 2026-2027-fall \
  --regulation /path/to/regulation.pdf \
  --report var/reports/timeline.json

# reviewable regulation catalog extraction (applies nothing)
python -m uniboot.academic.sources.regulation \
  --pdf /path/to/regulation.pdf \
  --out var/reports/regulation-catalog.json
```

The timetable and timeline commands support `--dry-run`, and every command
writes a review report that redacts instructor names from repeated quotes.
Ingestions are idempotent and report what they could not map.

See [docs/academic-data.md](docs/academic-data.md) for the source inventory,
the verification model and the deliberately unimported material.

### 5. Ingest documents (RAG)

PDF, DOCX, TXT, Markdown/CSV/JSON, HTML and http(s) URLs are supported.
Identical bytes for the same source are a no-op; a changed file supersedes the
previous document, keeps its chunks for history and drops its stale vectors.

```bash
cd backend
python -m uniboot.cli ingest --path "/path/to/regulation.pdf" \
  --document-type academic_regulation
python -m uniboot.cli ingest --url "https://example.edu/page" --document-type knowledge
python -m uniboot.cli list-documents
```

Without API keys, set `EMBEDDING_PROVIDER=hashing` and
`LLM_PROVIDER=dev-extractive` (or `QDRANT_LOCAL_PATH` for an embedded Qdrant).
These are deterministic development fallbacks, not a language model.

### 6. Frontend

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. Sign in with an email (or as a guest), then chat:
answers stream token by token, citations open inline, tentative/unverified
statuses are badged, and history is persisted per user. The sidebar shows live
backend status.

### Tests

```bash
cd backend
pytest -q                       # 126 passed, 18 skipped
```

The skipped tests need a disposable PostgreSQL database; the fixture truncates
every table and applies migrations itself:

```bash
createdb uniboot_scratch
UNIBOOT_TEST_DATABASE_URL=postgresql+asyncpg://localhost/uniboot_scratch \
  pytest -q
```

Also run `ruff check . && ruff format --check .`, `alembic check`, and
`cd ../frontend && npm run build`. The backend uses `hashing` embeddings and
`dev-extractive` answers under test, so no API key or Qdrant server is required.

---

## Roadmap

| Phase | Scope | State |
|---|---|---|
| **0** | Repo scaffold, config, health, chat shell, audit | ✅ |
| **1** | Academic schema, Alembic, per-source ingesters, provenance, stable occurrence identity and reconciliation | ✅ (catalog PDF extraction deferred) |
| 1b | Reviewed catalog extraction from the regulation PDF | ✅ |
| **2** | Document ingestion → chunks → embeddings → Qdrant + PostgreSQL FTS | ✅ (offline providers verified; live providers pending) |
| **3** | Grounded RAG with citations, routing and SSE streaming | ✅ |
| **4** | Authentication, conversations, per-user history | ✅ |
| 5 | Follow-up context and query rewriting | ✅ (rolling summaries still planned) |
| 6 | Document library management UI | partial (upload/list/delete API; UI shows sources only) |
| 7 | Evaluation baseline + hardening (live embeddings/LLM, rate limits) | planned |

Full details, evidence and risks: [docs/audit.md](docs/audit.md). Verified vs
unverified behaviour: [docs/handover.md](docs/handover.md).

---

## Data & privacy

The sources contain real instructor names, and the regulation and timetable
contain official academic data. None of that is committed here. The ingesters
read the files from local, ignored paths; the repository contains only the
schema, migrations and synthetic test fixtures. `.gitignore` excludes source
documents, database dumps and exports, and the test suite fails if a tracked
file contains instructor honorifics or a source document extension.

Source files are treated as read-only. Their regulation, timetable and
announcement are registered as documents with hashes, scopes and provenance.
The regulation is also chunked and indexed for retrieval; its chunks keep the
same document row, so citations point back to the original source.
