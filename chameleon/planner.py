"""Planning orchestration for Chameleon's structured test plans.

The planner coordinates source discovery inputs, project indexing, cache
lookups, and analyzer execution. This keeps the generator focused on output
rendering while the planner owns analysis lifecycle concerns.
"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from .analyzer import analyze_file, build_project_index
from .cache import TestPlanCache
from .models import ModuleAnalysis


def _resolve_module_name(source_path: Path, project_root: Path) -> str:
    """Resolve the importable module name for a source file."""
    relative_path = source_path.resolve().relative_to(project_root.resolve())
    if relative_path.name == "__init__.py":
        parts = list(relative_path.parts[:-1])
    else:
        parts = list(relative_path.parts)
        parts[-1] = Path(parts[-1]).stem
    return ".".join(parts) if parts else source_path.stem


def _hash_file(path: Path) -> str:
    """Return a stable content hash for one source file."""
    digest = sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


class ProjectPlanner:
    """Coordinate indexing, caching, and module analysis for one project."""

    def __init__(self, project_root: Path, source_files: list[Path]) -> None:
        self.project_root = project_root.resolve()
        self.source_files = [source_file.resolve() for source_file in source_files]
        self.project_index = build_project_index(self.source_files, project_root=self.project_root)
        self.cache = TestPlanCache(self.project_root)
        self.module_hashes = self._build_module_hashes()

    def syntax_error_for(self, source_file: Path) -> SyntaxError | None:
        """Return any syntax error recorded for the given file."""
        return self.project_index["syntax_errors"].get(str(source_file.resolve()))

    def analyze_module(self, source_file: Path) -> ModuleAnalysis:
        """Return a structured analysis for one source file, using cache when possible."""
        source_path = source_file.resolve()
        module_name = _resolve_module_name(source_path, self.project_root)
        dependency_hashes = self._dependency_hashes_for(module_name, source_path)
        cached_analysis = self.cache.get(source_path, dependency_hashes)
        if cached_analysis is not None:
            return cached_analysis

        legacy_analysis = analyze_file(
            str(source_path),
            project_root=self.project_root,
            project_index=self.project_index,
        )
        module_analysis = ModuleAnalysis.from_legacy_dict(
            legacy_analysis,
            source_hash=self.module_hashes.get(module_name, _hash_file(source_path)),
            dependency_hashes=dependency_hashes,
            cache_state="fresh",
        )
        self.cache.set(module_analysis)
        return module_analysis

    def finalize(self) -> None:
        """Prune stale cache entries and save the cache to disk."""
        self.cache.prune(self.source_files)
        self.cache.save()

    def _build_module_hashes(self) -> dict[str, str]:
        """Return source hashes for every indexed project module."""
        return {
            module_name: _hash_file(Path(module_record["file_path"]))
            for module_name, module_record in self.project_index["modules"].items()
        }

    def _dependency_hashes_for(self, module_name: str, source_path: Path) -> dict[str, str]:
        """Return the hashes that determine whether a module cache entry is still valid."""
        module_record = self.project_index["modules"].get(module_name)
        dependency_hashes = {
            module_name: self.module_hashes.get(module_name, _hash_file(source_path)),
        }
        if module_record is None:
            return dependency_hashes

        imported_module_names = {
            helper_record["module_name"]
            for helper_record in module_record["imported_local_functions"].values()
        }
        for imported_module_name in sorted(imported_module_names):
            if imported_module_name in self.module_hashes:
                dependency_hashes[imported_module_name] = self.module_hashes[imported_module_name]
        return dependency_hashes
