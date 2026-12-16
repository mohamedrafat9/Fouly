# Academic data sources and schema decisions

Phase 1 status: **schema, migrations and per-source ingesters implemented**.
Embeddings, Qdrant ingestion and conversational answer generation are Phase 2+.

All source files are read-only. Nothing derived from them containing personal
or instructor data is committed to this repository; the test suite uses
synthetic fixtures only.

---

## 1. Sources

Three sources are authoritative. Nothing else is imported.

| Source | Shape | What it proves | How it is used |
|---|---|---|---|
| AI program regulation PDF | 45 pages, 2022 edition | Curriculum, course codes, credits, prerequisites, program structure | Registered as a `documents` row. Catalog tables are extracted to a **reviewable** JSON report; only the approved course codes are applied. |
| Level-4 timetable Google Sheet | One tab (`الفرقة الرابعة`), 4 program blocks | Day, time, room, section and instructor per meeting for 2026-2027 fall, level 4 | Parsed into `sections` + `section_meetings` with row/column provenance. |
| Project/final-exam announcement TXT | 33 lines of informal text | Exam dates (some tentative), a shared 4–6 p.m. exam window, and project-discussion dates (some missing); it does not state project-submission deadlines | Parsed into `assessments` with an explicit verification status and source locator. |

Verified facts:

- the regulation is issued by **Assiut University**, Faculty of Computers and
  Information, and describes a 144-credit-hour AI program;
- the timetable is published by **Assiut Ahliya University**, Faculty of
  Computers and Artificial Intelligence, for level 4, first semester,
  2026-2027;
- the timetable's four blocks are the programs `CS`, `IS`, `AI`, `SE`. The
  numbers in the block headers (`100`, `4`, `116`, `160`) are **not**
  interpreted as codes or counts.

### Institutions are kept separate

`institutions` records the issuer of a document independently of the
institution that applies it.

- The regulation row belongs to `AUNI` (Assiut University).
- The timetable and the announcement rows belong to `AHU` (Assiut Ahliya
  University).
- `program_references` records the user-confirmed statement that the Ahliya AI
  program uses the Assiut University regulation as its academic reference.
  The regulation is never re-attributed to Ahliya, and no Ahliya document is
  attributed to Assiut University.

`programs.department_id` is nullable: the timetable names programs but not
departments, and no department is invented to fill the gap.

---

## 2. Schema

```
institutions ──< departments
      │              │
      │              └──< programs ──< study_plan_entries >── courses
      │                       │                                │
      │                       ├──< course_programs >────────────┤
      │                       └──< program_references           ├──< course_aliases
      │                                  │                     ├──< course_prerequisites
      ├──< documents ────────────────────┴──< document_scopes  ├──< sections >── academic_terms
      │        └──< assessments ────────────────────────────────┘        └──< section_meetings
      └──< courses.code_source_document_id
```

| Table | Purpose |
|---|---|
| `institutions` | Issuer/applier of a document (Assiut University, Assiut Ahliya University). |
| `departments` | Faculty departments, optionally linked to an institution. |
| `programs` | Degree programs (`AI`, `CS`, `IS`, `SE`) with optional department and institution. |
| `program_references` | Reviewed relationship between a program and a document, e.g. `academic_reference` with `confirmation_status = user_confirmed`. |
| `courses` | Catalog entities. `code` is nullable; `code_status` is `unverified` until a code is approved against the regulation, then `verified`. |
| `course_programs` | Many-to-many link for courses shared between programs. |
| `course_aliases` | Reviewed source spellings that resolve to one canonical course. No fuzzy auto-merge. |
| `course_prerequisites` | Structured prerequisite/corequisite links. |
| `academic_terms` | Term label, academic year, semester, dates, current flag. |
| `study_plan_entries` | Curriculum slots by level/semester, either a course or a labelled elective placeholder. |
| `sections` | An offering of a course in a term, with `program_id` and the printed `raw_section_no`. |
| `section_meetings` | Recurring weekly meetings: day, start/end, room, instructor, kind, provenance. |
| `assessments` | Exam/project events with `verification_status`, `date_basis`, quote and provenance. |
| `documents` | One row per source snapshot: type, URI, SHA-256, language, version, effective dates, source-updated time, supersede link, metadata. |
| `document_scopes` | What a document applies to: department, program, course and/or term. |

Design choices:

1. **Structured facts and documents are separate.** Dates, rooms and meetings
   are relational rows; regulations and announcements are documents. A
   structured row cites a document; a document never overrides a structured
   fact silently.
2. **Provenance is per record.** Every structured row carries
   `source_document_id` and a human-readable locator (`row 42`, `line 18`,
   `page 19`). Documents carry the content hash and retrieval time.
3. **Codes are opt-in.** Only five mappings are approved, each verified against
   the regulation: `CS451` Computer Animation, `AI421` Computer Vision,
   `AI414` Advanced Machine Learning, `AI431` Natural Language Processing,
   `AI451` Cognitive Robotics. Every other course keeps `code = NULL` and
   `code_status = 'unverified'`. The catalog is not assumed reviewed.
4. **No invented data.** Title-only sources leave code, credits and
   prerequisites empty. Missing English names stay empty. A missing year is
   derived from the declared term and marked as derived.
5. **Arabic matching normalization.** `title_normalized` unifies alef/yaa/
   taa-marbuta and removes diacritics for matching only; the displayed title
   keeps its original spelling.

---

## 3. Verification model

`assessments.verification_status` has four values, and no event is ever
promoted by assumption:

| Status | Meaning |
|---|---|
| `confirmed` | The source states the date as fixed (for example a back-reference saying the dates cannot change). |
| `tentative` | The source lists the date as proposed or unconfirmed. |
| `unscheduled` | An event exists but the source gives no date or only a relative window. |
| `needs_review` | The source is internally inconsistent (for example two candidate days, or a weekday that does not match the date). |

`assessments.date_basis` records where the stored date came from:

- `explicit` — written in the source;
- `derived_from_term` — the day/month are written and the year follows the
  declared academic term;
- `derived_from_weekday` — reserved for weekday-only statements;
- `unknown`.

`is_confirmed` is now a generated column: it always equals
`verification_status = 'confirmed'` and application code never writes it, so the
legacy name cannot disagree with the authoritative field.

Answers must say "tentative" for tentative events, "unscheduled" when no date
exists, and flag any conflict between a structured row and a document.

### Occurrence identity and reconciliation

An assessment occurrence is identified by
`(course_id, term_id, event_key, sequence)`. `event_key` names the logical event
(`exam:cognitive_robotics`, `project:nlp`) and `sequence` distinguishes
occurrences of it. Title, date, time, room and verification status are mutable
attributes:

- a title or wording correction updates the same occurrence;
- a date correction updates the same occurrence;
- `tentative → confirmed` updates the same occurrence;
- two similar-but-distinct statements (the two robotics discussions) stay two
  rows because their `sequence` differs;
- an occurrence missing from a newer snapshot is never deleted; it keeps its
  row, provenance and status and is marked `source_state = 'source_removed'`;
- an unmatched or ambiguous statement becomes an `unresolved` diagnostic with
  its locator and excerpt, never a silent `continue`.

`verification_source` records who set the status (`source_statement`,
`user_confirmed`, `reviewer`). A weaker source statement never silently
downgrades a confirmed or user-confirmed status.

Every extracted statement gets exactly one outcome, and the import report
asserts the balance:

```
extracted = inserted + updated + unchanged + deferred + rejected + unresolved
```

---

## 4. Ingesters

Each source has one module under `uniboot.academic.sources` and fails loudly
when its format changes. The timetable and timeline commands support `--dry-run`
(parse and report, no database). All three write a review file: schedule and
timeline redact honorific-prefixed names from any quote they repeat, while the
database keeps the exact quote for provenance.

### Timetable

```bash
cd backend
export DATABASE_URL=postgresql+asyncpg://uniboot:uniboot@localhost:5435/uniboot
alembic upgrade head

python -m uniboot.academic.sources.schedule_sheet \
  --csv /path/to/tab-export.csv \
  --regulation /path/to/regulation.pdf \
  --report var/reports/schedule.json
```

The parser validates the block layout (program header positions and section
labels) before reading any row. If a block moves, parsing aborts instead of
assigning meetings to the wrong program. Merged day cells are carried forward
per block; the assembly rows are counted and skipped.

### Timeline / final exams

```bash
python -m uniboot.academic.sources.timeline \
  --text "/path/to/projects timeline and final exams.txt" \
  --term 2026-2027-fall \
  --regulation /path/to/regulation.pdf \
  --report var/reports/timeline.json
```

Classification is rule-based and quote-preserving. A confirmation sentence may
appear *after* the dates it confirms; the extractor evaluates cues both forward
and backward within the paragraph. Two candidate days are stored as
`needs_review` with no date, and two distinct undated discussions are kept as
separate occurrences.

### Regulation

```bash
python -m uniboot.academic.sources.regulation \
  --pdf /path/to/regulation.pdf \
  --out var/reports/regulation-catalog.json
```

This writes raw table rows with page/table coordinates and a
`status: review_required` marker. It applies nothing. `--apply-approved` sets
only the five approved codes on courses that already exist; credits,
prerequisites and plan slots stay untouched until the extraction is reviewed.

**Dependency:** PDF extraction needs the optional extra:

```bash
pip install -e '.[extraction]'
```

---

## 5. Import results (2026-12-14)

Parsed from the real sources; no instructor names are reproduced here.

| Measure | Value |
|---|---|
| Timetable meetings | 106 (30 lectures, 76 labs) |
| Assembly rows skipped | 18 |
| Programs | 4 (`CS`, `IS`, `AI`, `SE`) |
| Distinct course titles | 19 |
| Meetings without a day/room/instructor | 0 |
| Timeline event groups | 10 |
| Timeline occurrences | 11 (5 exams, 6 project discussions) |
| Stored assessments | 11 (all occurrences, including both robotics discussions) |
| Exams confirmed / tentative | 2 / 3 |
| Project discussions confirmed / needs_review / unscheduled | 2 / 1 / 3 |
| Course codes approved / total courses | 5 / 17 |

Both ingesters are idempotent: a second run with the same bytes creates no new
documents, courses, sections, meetings or assessments and reports zero inserts.
A second timeline run reports `11 = 0 + 0 + 11 + 0 + 0 + 0`.

---

## 6. Open items

1. **Occurrence-identity migration.** Revision `3f2a9c1d4e70` replaces
   `uq_assessments_event` with `uq_assessments_occurrence`
   `(course_id, term_id, event_key, sequence)`, adds `source_state`,
   `verification_source` and the status/date checks, and makes `is_confirmed`
   generated. It was verified end to end on a disposable PostgreSQL 16 database.
   Applying it to a shared/persistent database needs explicit approval; use
   `backend/scripts/preflight_event_identity.sql` first and back up, because the
   downgrade cannot recover per-row occurrence identities or reconciliation
   state.
2. **Regulation catalog.** Raw extraction is deferred for review. Credits,
   prerequisites and study-plan slots are not imported.
3. **Course identity.** Shared courses are linked through `course_programs`.
   Two Software Quality titles differ by "and testing"; they are kept separate
   until a source proves they are the same course.
4. **Term convention.** Labels follow `YYYY-YYYY-fall|spring|summer`.
5. **Instructors.** Free text on meetings only, and never committed or
   exported. There is no instructors table because identity and assignment
   cannot be inferred from name strings.
6. **Time zone.** Meeting times are local wall-clock times (Africa/Cairo); no
   UTC conversion is applied.
7. **Source freshness.** The Google Sheet export exposes no public
   last-modified timestamp; only retrieval time and content hash are stored.
   The regulation's embedded PDF timestamps are recorded as `source_updated_at`
   for provenance only; no official issue or effective date is claimed.
