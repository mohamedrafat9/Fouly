"""Source-specific academic ingesters.

Each module owns exactly one source type and fails loudly on format changes:

* `regulation` - reviewable PDF catalog extraction (no silent import)
* `schedule_sheet` - the level-4 timetable Google Sheet export
* `timeline` - the cohort project/final-exam announcement

There is no CSV fallback and no seed data.
"""
