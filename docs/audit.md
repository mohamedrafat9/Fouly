# Uniboot AI — Architecture Audit & Plan

Status: **Phase 0 evidence (historical)**. This document records the evidence
behind the architecture at scaffold time. Everything under **Verified** was read
from source code on 2026-12-14; everything under **Assumption** still needs
confirmation. For the implemented system and its verified-vs-unverified status,
see [handover.md](handover.md).

Reference repositories were inspected read-only. No file in them was modified.

---

## 1. What exists (verified)

### Legacy prototype (read-only domain reference)
A prior single-purpose prototype was inspected read-only to confirm the academic
vocabulary only. Its spreadsheets and scripts are **not** a data source, are not
imported, and are not reproduced here.

| Fact | Evidence |
|---|---|
| Streamlit single-input app | one text input, no history |
| LangChain zero-shot ReAct agent | bounded iteration count, no retrieval |
| Data shape | day/time/subject/type/instructor/location rows and exam date/time rows |
| Missing | RAG, embeddings, vector store, citations, streaming, conversation memory, auth, database, API |

The takeaway is that a deterministic lookup agent over spreadsheets is not a RAG
system. Only the vocabulary (programs, sections, lecture/lab kinds, weekdays)
was retained, and the three authoritative sources replace its data entirely.

### `lo` (local RAG service)
**Verified by running its suite:** 91/91 tests pass on Python 3.12 in an isolated
venv with its own pins, no network.

Implemented: loaders (web/PDF/text), text cleaner, structure-aware Markdown
chunker, content-hash dedup, embedding provider ABC + OpenAI-compatible provider
+ local/hashing fallbacks, async Qdrant store with payload filters and score
threshold, retriever with preprocess/top-k/threshold/filters, keyword reranker,
budgeted context builder with numbered citations, grounded prompt with refusal
contract, chat client with SSE streaming, RAG pipeline returning sources,
FastAPI app with composition root, health/readiness, error taxonomy, request-id
logging, and a 5-metric evaluation harness.

Missing: conversation memory, query rewriting, auth, academic domain, frontend,
Git history.

### SupportIQ
Verified: MIME/extension validation, path-traversal-safe storage, streaming
upload, SHA-256 dedup, PyMuPDF page extraction, DOCX paragraphs + tables,
cleaning, chunking (1000/150) persisted to Postgres with status machine and
constraints, Cohere embedding provider with batching and error mapping.
**Not implemented:** vector writes (Qdrant is only in Compose), retrieval,
generation, RAG, auth, frontend (empty directory), evaluation (empty
directories). The Cohere provider has no caller in the codebase.

### PulseFlow-AI
Verified: JWT HS256 with issuer/audience/expiry, Argon2 hashing, active-user
check, role-scoped permissions, SQLAlchemy models + Alembic, LangGraph
classification/priority/retrieval/safety/resolution graph, Ollama client,
Chroma store, React 19 + Vite + TanStack Query frontend with Vitest/Playwright.
Caveats: RAG bound to ticket domain; `configs/rag.yaml` (800/120) disagrees with
code (500/100); knowledge base was never ingested in the working copy.

### ai_agents
Verified: multi-provider LangChain factory (OpenAI, xAI, Google, OpenRouter,
Groq) with per-provider key validation and a service layer with timeouts and
typed errors. Chroma usage is an experimental script; `rag_enabled = False`.

---

## 2. Capability comparison

| Capability | Legacy prototype | lo | SupportIQ | PulseFlow | Decision |
|---|---|---|---|---|---|
| Academic data model | CSV only | — | — | — | Rebuild in Postgres |
| Ingestion to vector DB | — | complete | partial (Postgres only) | complete (Chroma, unused) | Port from `lo` |
| Chunking | — | structure-aware | page-aware | Markdown 500/100 | Port from `lo` |
| Embeddings | — | complete | complete but unwired | local E5 | Port `lo` ABC, add API providers |
| Retrieval + filters | — | complete | — | no filters | Port from `lo` |
| Reranking | — | lexical only | — | — | Port, upgrade later |
| Citations | — | complete | — | labels only | Port from `lo` |
| Streaming | — | SSE | — | Ollama only | Port from `lo` |
| Conversation memory | — | — | — | — | Build |
| Query rewriting | — | — | — | — | Build |
| Auth | — | — | — | complete | Adapt later |
| Frontend chat | Streamlit | — | — | React ticket UI | Build new |
| Evaluation | — | 5 metrics | empty | — | Port from `lo` |

---

## 3. What to reuse and why

| Source | Component | Why |
|---|---|---|
| `lo` | `ingestion/pipeline.py`, chunker, cleaner, loaders | Tested end-to-end; dedup and clean contracts already correct |
| `lo` | `vectorstore/qdrant.py` | Async, filter translation, threshold, safe missing-collection handling |
| `lo` | `retrieval/retriever.py`, `reranker.py`, `ContextBuilder` | Citation-ready context with budget; reranker is dependency-free |
| `lo` | `generation/{llm,prompts}.py`, `rag/pipeline.py` | Grounded prompt, refusal contract, SSE, structured sources |
| `lo` | `evaluation/evaluator.py` | Gives objective retrieval/answer metrics before adding features |
| SupportIQ | upload validation, storage, DOCX extraction | Hardened file handling the prototype lacks |
| PulseFlow | JWT/Argon2, React API conventions | Standard, already written and understood |
| ai_agents | provider factory *pattern* | Reference for multi-provider selection; avoid its LangChain weight |

Not reused: LangGraph ticket graph, Streamlit, Ollama, Chroma, local
sentence-transformers, m-ragg providers (contain bugs), FastAPI framework clone.

---

## 4. Integration risks

1. **Import style.** `lo` modules import flat names (`from core.config import ...`)
   and rely on `sys.path`. Ports must be converted to the `uniboot.*` package.
2. **Sync/async embeddings.** SupportIQ's Cohere provider is a sync client;
   `lo` expects `async embed_texts`. Adapt, don't paste.
3. **Python pin.** `lo` is verified on 3.12 only; this repo targets
   `>=3.12,<3.14`. Re-verify after adding dependencies.
4. **No Git in `lo`.** Snapshot/copy the exact files into the new repo; never
   edit the original.
5. **Ports.** Existing projects occupy 5432/5433/5434 and 6333. This repo uses
   5435 (Postgres) and 6335 (Qdrant).
6. **8 GB RAM.** Keep Torch and local inference out of the default install.
7. **Data privacy.** The authoritative sources contain real instructor names.
   Do not commit them; ingesters read them from a local, ignored path and the
   registry/report layer never writes names out.
8. **Arabic normalization.** Embedding quality and keyword reranking both
   benefit from normalizing alef/yaa/taa-marbuta and diacritics. `lo` does not
   do this; add it during retrieval work and measure with the eval harness.

---

## 5. Smallest sensible architecture

```
React (Vite) chat
    │ REST + SSE
FastAPI
 ├── api/          health, documents, chat
 ├── chat/         memory, rewriting, orchestration, persistence
 ├── rag/          retrieval → context → prompt → generation
 ├── ingestion/    loaders, cleaner, chunker, pipeline
 ├── embeddings/   provider ABC + OpenAI-compatible/Cohere
 ├── generation/   ChatModel ABC + OpenAI-compatible
 ├── retrieval/    retriever, reranker, context builder
 ├── academic/     departments, courses, sections, exams, FAQ
 ├── documents/    registry + service
 └── core/         config, db, logging, errors
        │                     │
   PostgreSQL              Qdrant
```

No Redis, no queue, no agent framework, no microservices. One deployable API,
one database, one vector collection with payload filters.

---

## 6. Academic data model (implemented)

Phase 1 replaced the provisional sketch with a source-backed model. See
[academic-data.md](academic-data.md) for the source inventory, evidence and open
decisions.

```
institutions ──< departments ──< programs ──< study_plan_entries >── courses
                                      │                             ├──< course_aliases
                                      ├──< course_programs >────────┤
                                      └──< program_references       ├──< course_prerequisites
                                              │                     ├──< sections >── academic_terms
                                              │                     │        └──< section_meetings
                                              │                     └──< assessments
documents ─────────────────────────────────────┴──< document_scopes
```

Key points:

- **Institutions, departments and programs are distinct.** Documents carry an
  issuer institution; the regulation's departments are not copied onto the
  timetable's program blocks, and `programs.department_id` stays empty when the
  source does not state one.
- **Titles first, codes later.** The timetable provides titles only, so
  `courses.code` is nullable and unknown codes/credits/prerequisites are left
  empty. Only five codes are approved from the regulation; the rest stay
  `unverified`.
- **Offerings vs curriculum.** `study_plan_entries` describes the plan;
  `sections` + `section_meetings` describe what is taught in a term.
- **No silent certainty.** `assessments` stores exams and project events with
  a `source_quote` and an explicit `verification_status`
  (`confirmed`/`tentative`/`unscheduled`/`needs_review`). Derived years are
  marked `derived_from_term`; two candidate days are never collapsed into
  one.
- **Provenance everywhere.** Every structured row has `source_document_id` and
  `source_locator`; `documents` stores the hash, version, language, effective
  dates and current flag. `document_scopes` attaches a document to any
  combination of department, program, course and term, so regulations,
  announcements, project instructions and lecture notes need no new tables.
- **Terms are explicit.** The timetable states its term and level; the
  announcement is tagged with the same declared term. Labels follow
  `YYYY-YYYY-fall|spring|summer` and are never inferred from file names.

Conversations and users remain future tables (Phase 4/6):

```
users(id, email unique, password_hash, full_name, role, created_at)
conversations(id, user_id fk null, title, course_id fk null,
              summary, created_at, updated_at)
messages(id, conversation_id fk, seq, role, content, sources jsonb,
         token_count, created_at, unique(conversation_id, seq))
```

`messages.sources` will store cited chunk payloads so replay does not re-query
Qdrant. Qdrant payload will reuse the document scope fields (`document_id`,
`department_id`, `program_id`, `course_id`, `term_id`, `source_type`,
`language`, `chunk_index`).

---

## 7. Execution flows

**Ingestion (CLI or admin endpoint)**
```
source → clean → dedup by (source, content_hash) → chunk
       → embed (batched) → upsert Qdrant points + payload
       → upsert documents row
```

**Chat**
```
POST /conversations/{id}/messages
 1. load last N messages + summary
 2. if history exists: rewrite follow-up into a standalone query
 3. embed query
 4. Qdrant search(top_k≈20, threshold, filters: course_id/department_id)
 5. rerank → take top 5
 6. build numbered context
 7. stream answer (SSE) with [n] citations
 8. persist user + assistant messages, sources, update summary when long
```

Academic facts (times, rooms, exam dates) come from SQL, not vectors. Documents
and policies come from Qdrant. The router decides which path a question needs.

---

## 8. Roadmap

| Phase | Scope | State |
|---|---|---|
| 0 | Repo, backend/frontend skeleton, config, health, docs | done |
| 1 | Academic schema + Alembic + per-source ingesters | done (catalog extraction and one gated constraint pending) |
| 2 | Ingestion port (upload/URL → Qdrant) | next |
| 3 | Single-turn RAG with citations + SSE | planned |
| 4 | Conversations, history persistence | planned |
| 5 | Query rewriting + rolling summary | planned |
| 6 | Authentication and per-user history | planned |
| 7 | Document library + chat UI polish | planned |
| 8 | Evaluation baseline + hardening | planned |

---

## 9. Open questions

Answered by the dataset inspection:

- The regulation and announcements are Arabic; the program is taught in English
  and course tables include English names. The corpus is mixed, so a
  multilingual embedding model is required.
- The three authoritative sources are the regulation, the timetable export and
  the announcement; no other dataset is canonical.

Still open:

1. Should retrieval be scoped to the student's department/section by default?
2. Who uploads documents — admins only or instructors per course?
3. Is anonymous chat needed for a demo, or authenticated-only?
4. Preferred LLM provider/budget (OpenRouter, Groq, OpenAI, Cohere)?
5. Which term-naming convention should be fixed before multi-term schedules?
6. Does `عام` mean a genuinely general section? (Blocks section-specific answers.)
