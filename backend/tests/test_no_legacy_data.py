"""Guard rails: no legacy prototype data and no real academic data in git.

The token and the file names are assembled at runtime so this test file does not
itself contain the strings it forbids.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED_DIRS = ("backend/src", "backend/tests", "backend/alembic", "backend/scripts", "docs")
SCANNED_FILES = ("README.md", "backend/pyproject.toml", ".gitignore")
TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".sql",
    ".toml",
    ".txt",
    ".yml",
    ".yaml",
    ".json",
    ".ini",
    ".cfg",
    ".ts",
    ".tsx",
    ".css",
    ".html",
}


def _iter_text_files():
    for directory in SCANNED_DIRS:
        base = REPO_ROOT / directory
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            if path.suffix in TEXT_SUFFIXES:
                yield path
    for name in SCANNED_FILES:
        path = REPO_ROOT / name
        if path.exists():
            yield path


def test_no_legacy_prototype_references() -> None:
    legacy = "fo" + "uly"
    offenders = []
    for path in _iter_text_files():
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        if legacy in text:
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], f"legacy prototype references remain in: {offenders}"


def test_no_legacy_csv_filenames_are_referenced() -> None:
    banned = ("my_schedule_ai_sec4", "exams.csv")
    offenders = []
    for path in _iter_text_files():
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        for token in banned:
            if token in text and path.suffix != ".py":
                offenders.append(f"{path.relative_to(REPO_ROOT)} -> {token}")
    assert offenders == []


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _tracked_files() -> list[str]:
    """Tracked files plus untracked files that are not ignored.

    The second group is what a `git add -A` would commit, so the privacy checks
    cover work that has not been committed yet.
    """
    result = _git("ls-files", "--cached", "--others", "--exclude-standard")
    if result.returncode != 0:
        pytest.skip("not a git checkout")
    return sorted({line for line in result.stdout.splitlines() if line})


def test_no_source_data_directories_are_tracked() -> None:
    tracked = _tracked_files()
    forbidden_prefixes = (
        "backend/var/",
        "var/",
        "data/",
        "backend/data/",
        "storage/",
        "backend/storage/",
        "Uniboot-" + "Academic-Data/",
    )
    offenders = [name for name in tracked if name.startswith(forbidden_prefixes)]
    assert offenders == []


def test_no_source_documents_are_tracked() -> None:
    tracked = _tracked_files()
    forbidden_suffixes = (".pdf", ".csv", ".xlsx", ".xls", ".docx")
    offenders = [name for name in tracked if name.lower().endswith(forbidden_suffixes)]
    assert offenders == []


def test_no_instructor_honorifics_are_tracked() -> None:
    # The sources prefix instructor names with honorific markers; this test
    # reconstructs them from code points so this file itself stays clean.
    markers = ("\u0623.\u062f/", "\u0623.\u0645.\u062f/", "\u0645.\u0645/", "\u062f/")
    offenders = []
    for name in _tracked_files():
        path = REPO_ROOT / name
        if not path.exists() or path.suffix not in TEXT_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for marker in markers:
            if marker in text:
                offenders.append(f"{name} -> {marker}")
                break
    assert offenders == [], f"instructor names may be tracked in: {offenders}"


def test_gitignore_covers_local_data_and_dumps() -> None:
    text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    lines = {line.strip() for line in text.splitlines()}
    for pattern in ("var/", "data/", "storage/", "*.dump", "*.sql.gz", "*.pdf", "*.csv"):
        assert pattern in lines, f".gitignore must ignore {pattern}"
