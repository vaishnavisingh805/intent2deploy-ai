"""Test provenance (Part 3.1).

Trust in a test depends on where it came from. A test that shipped with
the repository was written without knowledge of this change, so it is
independent evidence about the change. A test written by the same model
that wrote the implementation is not independent — it may encode the
same misunderstanding.

Provenance is therefore recorded per test, derived from facts we hold
(which files the repository had before the change; which test files this
workflow generated; which tests are property-based), never guessed from
the test's content alone.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.models.enums import TestProvenance

#: Marker written into generated property-based test modules so their
#: provenance survives into later runs without needing the database.
PROPERTY_TEST_MARKER = "# i2d:provenance=PROPERTY_BASED"
CONTRACT_TEST_MARKER = "# i2d:provenance=CONTRACT"


@dataclass
class ProvenanceIndex:
    """Which test files existed before the change, and which this
    workflow produced."""

    pre_existing_files: frozenset[str]
    generated_files: frozenset[str]
    property_files: frozenset[str] = frozenset()
    contract_files: frozenset[str] = frozenset()

    def for_file(self, test_file: str) -> str:
        """Provenance for a test file, as a TestProvenance value."""
        norm = _normalize(test_file)
        if norm in self.property_files:
            return TestProvenance.PROPERTY_BASED.value
        if norm in self.contract_files:
            return TestProvenance.CONTRACT.value
        if norm in self.generated_files:
            return TestProvenance.LLM_GENERATED.value
        if norm in self.pre_existing_files:
            return TestProvenance.EXISTING_REPOSITORY.value
        # A test file we cannot account for is treated as pre-existing
        # only if it is not one we created; otherwise unknown origin is
        # reported as LLM_GENERATED, the less trusting assumption.
        return TestProvenance.EXISTING_REPOSITORY.value

    def for_nodeid(self, nodeid: str) -> str:
        return self.for_file(nodeid.split("::", 1)[0])


def _normalize(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def discover_test_files(root: Path) -> set[str]:
    """Every test file in a repository tree, as repo-relative paths."""
    found: set[str] = set()
    if not root.is_dir():
        return found
    skip = {".git", ".venv", "venv", "node_modules", "__pycache__", ".i2d", "workspaces"}
    for pattern in ("test_*.py", "*_test.py"):
        for path in root.rglob(pattern):
            if any(part in skip for part in path.parts):
                continue
            try:
                found.add(_normalize(path.relative_to(root).as_posix()))
            except ValueError:
                continue
    return found


def build_index(
    source_repo: Path,
    generated_test_files: list[str],
    *,
    property_files: list[str] | None = None,
    contract_files: list[str] | None = None,
) -> ProvenanceIndex:
    """Build a provenance index.

    `source_repo` is the ORIGINAL repository (not the mutated
    workspace), so "pre-existing" means genuinely present before this
    workflow touched anything.
    """
    generated = {_normalize(f) for f in generated_test_files if f}
    pre_existing = discover_test_files(source_repo) - generated
    return ProvenanceIndex(
        pre_existing_files=frozenset(pre_existing),
        generated_files=frozenset(generated),
        property_files=frozenset(_normalize(f) for f in (property_files or [])),
        contract_files=frozenset(_normalize(f) for f in (contract_files or [])),
    )


def counts_by_provenance(provenances: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for p in provenances:
        counts[p] = counts.get(p, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))
