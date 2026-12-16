-- Preflight for migration 3f2a9c1d4e70 (stable occurrence identity).
-- Changes no data. Run against the target database before upgrading:
--
--   psql "$DATABASE_URL" -f backend/scripts/preflight_event_identity.sql
--
-- Every query below returns rows only when something must be fixed first.
-- An empty result (0 rows) means the migration's guards will not abort.

\echo '== 1. Assessments with no term (migration makes term_id NOT NULL) =='
SELECT id, course_id, kind, title
FROM assessments
WHERE term_id IS NULL;

\echo '== 2. Assessments that violate status/date rules =='
SELECT id, verification_status, held_on, date_basis, starts_at, ends_at
FROM assessments
WHERE (held_on IS NULL AND date_basis <> 'unknown')
   OR (held_on IS NOT NULL AND date_basis = 'unknown')
   OR (verification_status = 'confirmed' AND held_on IS NULL)
   OR (verification_status = 'unscheduled' AND held_on IS NOT NULL)
   OR (ends_at IS NOT NULL AND starts_at IS NULL)
   OR (starts_at IS NOT NULL AND ends_at IS NOT NULL AND ends_at <= starts_at);

\echo '== 3. Section meetings with a non-increasing time range =='
SELECT id, section_id, day_of_week, start_time, end_time
FROM section_meetings
WHERE end_time <= start_time;

\echo '== 4. Program codes that collide across institutions =='
SELECT code, count(*) AS rows, array_agg(institution_id::text) AS institutions
FROM programs
GROUP BY code
HAVING count(*) > 1
ORDER BY rows DESC;

\echo '== 5. Codeless courses whose normalized title is not unique =='
SELECT title_normalized, count(*) AS rows
FROM courses
WHERE code IS NULL
GROUP BY title_normalized
HAVING count(*) > 1
ORDER BY rows DESC;

\echo '== 6. Alias spellings that point at more than one course =='
SELECT alias_normalized, count(*) AS rows, array_agg(course_id::text) AS courses
FROM course_aliases
GROUP BY alias_normalized
HAVING count(*) > 1
ORDER BY rows DESC;

\echo '== 7. More than one current academic term =='
SELECT id, name
FROM academic_terms
WHERE is_current;

\echo '== 8. Informational: existing identity state =='
-- Before the migration there is no event_key/sequence; this reports what the
-- backfill will label `legacy:<kind>:<id8>`.
SELECT kind, count(*) AS rows
FROM assessments
GROUP BY kind
ORDER BY kind;

\echo '== 9. Informational: verification-status distribution before backfill =='
SELECT verification_status, count(*) AS rows
FROM assessments
GROUP BY verification_status
ORDER BY verification_status;
