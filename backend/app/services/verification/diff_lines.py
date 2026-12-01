"""Which source lines a change actually touched.

Whole-repository coverage says almost nothing about a change: a project
at 85% coverage can add a completely untested function and barely move
the number. The metric that matters is whether the *changed* lines were
executed by a test, so this module recovers the changed line numbers
(in the post-change file) from the unified diff that was applied.
"""
from __future__ import annotations

import re

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def added_lines(patch: str) -> list[int]:
    """Line numbers in the NEW file that this patch adds or modifies.

    Deletions are deliberately excluded: a deleted line has no line in
    the new file to cover. A modified line appears as a deletion plus an
    addition in a unified diff, so it is correctly reported as added.
    """
    if not patch:
        return []

    lines: list[int] = []
    new_line = 0
    in_hunk = False
    for raw in patch.splitlines():
        header = _HUNK_HEADER_RE.match(raw)
        if header:
            new_line = int(header.group(1))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        # "\ No newline at end of file" is metadata, not content.
        if raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            lines.append(new_line)
            new_line += 1
        elif raw.startswith("-"):
            continue  # consumes an old-file line only
        else:
            new_line += 1  # context line
    return sorted(set(lines))


#: Paths that are delivery scaffolding rather than application behaviour.
#: Their lines are excluded from changed-line coverage and from mutation
#: targeting, and reported separately.
#:
#: Why: a workflow that adds CI and container files alongside a small code
#: change produces far more scaffolding lines than application lines. A CI
#: helper script is executed by CI, not by the repository's test suite, so
#: counting its lines as "changed lines a test should cover" drowns the
#: application signal — one such change measured 3% coverage overall while
#: the application file it actually touched was at 16%. That number would
#: block the gate for the wrong reason and tell the developer nothing.
_SCAFFOLDING_PREFIXES = (
    ".github/",
    ".gitlab/",
    "ci/",
    "deploy/",
    "k8s/",
    "charts/",
)
_SCAFFOLDING_NAMES = (
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    ".dockerignore",
    "makefile",
    "procfile",
)
_SCAFFOLDING_SUFFIXES = (".md", ".rst", ".txt", ".cfg", ".ini", ".toml", ".yml", ".yaml", ".lock", ".json")


def _normalize_path(file: str) -> str:
    """Normalise a repository path without destroying a leading dot.

    `str.lstrip("./")` strips any leading `.` and `/` CHARACTERS, not the
    prefix — so `.github/workflows/ci.yml` becomes `github/workflows/...`
    and a `.github/` prefix check silently never matches. Only a literal
    "./" prefix is removed here.
    """
    normalized = file.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def is_application_code(file: str) -> bool:
    """Whether a changed file holds behaviour the test suite should cover."""
    normalized = _normalize_path(file).lower()
    if any(normalized.startswith(p) for p in _SCAFFOLDING_PREFIXES):
        return False
    name = normalized.rsplit("/", 1)[-1]
    if name in _SCAFFOLDING_NAMES:
        return False
    return not normalized.endswith(_SCAFFOLDING_SUFFIXES)


def changed_lines_by_file(
    changes: list[tuple[str, str]], *, application_only: bool = True
) -> tuple[dict[str, list[int]], list[str]]:
    """Map file path -> changed line numbers for a list of (file, patch).

    Several patches against one file are merged, so a file changed by
    more than one proposed change is reported once.

    Returns `(changed_lines, excluded_files)`. With `application_only`,
    delivery scaffolding (CI workflows, Dockerfiles, docs) is excluded
    from the measured set and named in `excluded_files`, so the exclusion
    is visible rather than silent.
    """
    result: dict[str, set[int]] = {}
    excluded: list[str] = []
    for file, patch in changes:
        if not file:
            continue
        if application_only and not is_application_code(file):
            excluded.append(file)
            continue
        result.setdefault(file, set()).update(added_lines(patch))
    return (
        {file: sorted(lines) for file, lines in result.items() if lines},
        sorted(set(excluded)),
    )
