"""Changed-line and changed-branch coverage, measured by coverage.py.

Answers one narrow question with real data: of the lines this change
added or modified, which ones did a test actually execute?

When coverage could not be measured the result is marked `available =
False` and no percentage is produced. A fabricated 0% would read as "the
tests cover nothing", which is a different and possibly false claim.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class FileCoverage:
    file: str
    changed_lines: list[int] = field(default_factory=list)
    covered_lines: list[int] = field(default_factory=list)
    missing_lines: list[int] = field(default_factory=list)
    changed_branches: int = 0
    covered_branches: int = 0

    @property
    def changed_line_coverage(self) -> float | None:
        if not self.changed_lines:
            return None
        return round(len(self.covered_lines) / len(self.changed_lines), 4)


@dataclass
class CoverageReport:
    available: bool
    files: list[FileCoverage] = field(default_factory=list)
    unavailable_reason: str = ""
    #: Changed files deliberately left out of the measurement (CI
    #: workflows, Dockerfiles, docs). Named so the exclusion is visible.
    excluded_files: list[str] = field(default_factory=list)

    @property
    def total_changed_lines(self) -> int:
        return sum(len(f.changed_lines) for f in self.files)

    @property
    def total_covered_changed_lines(self) -> int:
        return sum(len(f.covered_lines) for f in self.files)

    @property
    def changed_line_coverage(self) -> float | None:
        """covered changed lines / changed lines, or None when there is
        nothing measurable (no coverage data, or no changed executable
        lines at all — e.g. a docs-only change)."""
        if not self.available:
            return None
        total = self.total_changed_lines
        if total == 0:
            return None
        return round(self.total_covered_changed_lines / total, 4)

    @property
    def changed_branch_coverage(self) -> float | None:
        if not self.available:
            return None
        total = sum(f.changed_branches for f in self.files)
        if total == 0:
            return None
        return round(sum(f.covered_branches for f in self.files) / total, 4)

    @property
    def uncovered_files(self) -> list[str]:
        return [f.file for f in self.files if f.changed_lines and not f.covered_lines]


def _normalize(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def _match_key(coverage_files: dict, wanted: str) -> str | None:
    """Find the coverage.py entry for a repository-relative path.

    coverage.py may report paths relative to its run directory or with a
    `src/` prefix, so fall back to a suffix match before giving up.
    """
    wanted_norm = _normalize(wanted)
    if wanted_norm in coverage_files:
        return wanted_norm
    for key in coverage_files:
        if _normalize(key) == wanted_norm:
            return key
    candidates = [k for k in coverage_files if _normalize(k).endswith("/" + wanted_norm)]
    if len(candidates) == 1:
        return candidates[0]
    return None


def build(
    coverage_json_path: Path | None,
    changed_lines: dict[str, list[int]],
    *,
    unavailable_reason: str = "",
    excluded_files: list[str] | None = None,
) -> CoverageReport:
    """Intersect `changed_lines` with a coverage.py JSON report."""
    excluded = list(excluded_files or [])
    if not changed_lines:
        return CoverageReport(
            available=False,
            unavailable_reason="This change touches no executable Python lines, so changed-line coverage does not apply.",
            excluded_files=excluded,
        )
    if coverage_json_path is None or not coverage_json_path.is_file():
        return CoverageReport(
            available=False,
            unavailable_reason=unavailable_reason or "No coverage.py report was produced for this run.",
            excluded_files=excluded,
        )
    try:
        data = json.loads(coverage_json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return CoverageReport(
            available=False,
            unavailable_reason=f"Coverage report could not be read: {exc}",
            excluded_files=excluded,
        )

    coverage_files = data.get("files") or {}
    files: list[FileCoverage] = []
    for file, lines in sorted(changed_lines.items()):
        if not file.endswith(".py"):
            continue  # coverage.py measures Python only; reported as a limitation
        key = _match_key(coverage_files, file)
        if key is None:
            # The file was changed but coverage never imported it: every
            # changed line is genuinely uncovered, which is a real finding.
            files.append(FileCoverage(file=file, changed_lines=list(lines), missing_lines=list(lines)))
            continue

        entry = coverage_files[key]
        executed = set(entry.get("executed_lines") or [])
        changed_set = set(lines)
        covered = sorted(changed_set & executed)
        missing = sorted(changed_set - executed)

        # Branch data: coverage.py reports executed/missing branch arcs as
        # [source_line, destination_line] pairs. Count only branches whose
        # source line is one this change touched.
        executed_branches = [b for b in (entry.get("executed_branches") or []) if b and b[0] in changed_set]
        missing_branches = [b for b in (entry.get("missing_branches") or []) if b and b[0] in changed_set]

        files.append(
            FileCoverage(
                file=file,
                changed_lines=sorted(changed_set),
                covered_lines=covered,
                missing_lines=missing,
                changed_branches=len(executed_branches) + len(missing_branches),
                covered_branches=len(executed_branches),
            )
        )

    if not files:
        return CoverageReport(
            available=False,
            unavailable_reason="No changed Python files to measure (coverage.py measures Python only).",
            excluded_files=excluded,
        )
    return CoverageReport(available=True, files=files, excluded_files=excluded)
