"""Runtime coverage integration for Chameleon.

This module measures generated tests against scanned source files using
``coverage.py`` and ``pytest``. It is intentionally separated from the static
analyzer so runtime reporting can evolve independently from planning.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class FileCoverageMetrics:
    """Describe measured line and branch coverage for one source file."""

    file_path: str
    relative_path: str
    line_percent: float
    branch_percent: float | None
    covered_lines: int
    statement_count: int
    covered_branches: int
    branch_count: int


@dataclass(slots=True)
class CoverageMeasurement:
    """Describe one measured coverage run over a generated test target."""

    pytest_exit_code: int
    line_percent: float
    branch_percent: float | None
    files: list[FileCoverageMetrics]


class CoverageUnavailableError(RuntimeError):
    """Raised when runtime coverage measurement dependencies are missing."""


def _load_coverage_dependencies():
    """Import ``coverage`` and ``pytest`` only when measurement is requested."""
    try:
        import coverage  # type: ignore
    except ImportError as error:
        raise CoverageUnavailableError(
            "Measured coverage requires the `coverage` package. Install it with `py -m pip install coverage`."
        ) from error

    try:
        import pytest  # type: ignore
    except ImportError as error:
        raise CoverageUnavailableError(
            "Measured coverage requires `pytest` to be installed."
        ) from error

    return coverage, pytest


def _is_source_file(path: Path, project_root: Path, tests_path: Path) -> bool:
    """Return whether a measured file should count as project source."""
    resolved = path.resolve()
    try:
        resolved.relative_to(project_root)
    except ValueError:
        return False
    try:
        resolved.relative_to(tests_path)
        return False
    except ValueError:
        return resolved.suffix == ".py"


def measure_project_coverage(
    project_root: str | Path,
    tests_path: str | Path,
    *,
    branch: bool = True,
) -> CoverageMeasurement:
    """Run generated tests under coverage and return per-file metrics."""
    coverage, pytest = _load_coverage_dependencies()

    resolved_project_root = Path(project_root).resolve()
    resolved_tests_path = Path(tests_path).resolve()
    if not resolved_tests_path.exists():
        raise FileNotFoundError(f"Coverage test target not found: {resolved_tests_path}")

    coverage_session = coverage.Coverage(
        branch=branch,
        data_file=None,
        source=[str(resolved_project_root)],
    )
    coverage_session.start()
    pytest_exit_code = pytest.main(
        [
            "-p",
            "no:cacheprovider",
            str(resolved_tests_path),
        ]
    )
    coverage_session.stop()
    coverage_session.save()

    metadata_dir = resolved_project_root / ".chameleon"
    metadata_dir.mkdir(parents=True, exist_ok=True)
    json_path = metadata_dir / "coverage-report.json"
    coverage_session.json_report(outfile=str(json_path))
    payload = json.loads(json_path.read_text(encoding="utf-8"))

    files: list[FileCoverageMetrics] = []
    total_covered_lines = 0
    total_statements = 0
    total_covered_branches = 0
    total_branches = 0

    for file_path, file_payload in payload.get("files", {}).items():
        resolved_file_path = Path(file_path).resolve()
        if not _is_source_file(resolved_file_path, resolved_project_root, resolved_tests_path):
            continue

        summary = file_payload.get("summary", {})
        covered_lines = int(summary.get("covered_lines", 0))
        statement_count = int(summary.get("num_statements", 0))
        covered_branches = int(summary.get("covered_branches", 0))
        branch_count = int(summary.get("num_branches", 0))
        line_percent = (
            100.0
            if statement_count == 0
            else (covered_lines / statement_count) * 100.0
        )
        branch_percent = (
            None
            if branch_count == 0
            else (covered_branches / branch_count) * 100.0
        )

        files.append(
            FileCoverageMetrics(
                file_path=str(resolved_file_path),
                relative_path=resolved_file_path.relative_to(resolved_project_root).as_posix(),
                line_percent=line_percent,
                branch_percent=branch_percent,
                covered_lines=covered_lines,
                statement_count=statement_count,
                covered_branches=covered_branches,
                branch_count=branch_count,
            )
        )
        total_covered_lines += covered_lines
        total_statements += statement_count
        total_covered_branches += covered_branches
        total_branches += branch_count

    total_line_percent = (
        100.0
        if total_statements == 0
        else (total_covered_lines / total_statements) * 100.0
    )
    total_branch_percent = (
        None
        if total_branches == 0
        else (total_covered_branches / total_branches) * 100.0
    )

    return CoverageMeasurement(
        pytest_exit_code=pytest_exit_code,
        line_percent=total_line_percent,
        branch_percent=total_branch_percent,
        files=sorted(files, key=lambda file_metric: file_metric.relative_path),
    )
