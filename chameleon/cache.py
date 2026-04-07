"""Cache management for Chameleon's structured test plans.

The cache stores module analyses in a project-local ``.chameleon`` folder so
repeat scans can reuse unchanged results instead of re-running analysis.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Any

from .models import ModuleAnalysis, TestPlan


def _framework_fingerprint() -> str:
    """Return a hash of the framework files that affect analysis semantics."""
    package_dir = Path(__file__).resolve().parent
    digest = sha256()
    for path in sorted(package_dir.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative_path = path.relative_to(package_dir).as_posix()
        digest.update(relative_path.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


class TestPlanCache:
    """Persist and restore module analyses for one project root."""

    CACHE_VERSION = 4

    def __init__(self, project_root: Path, cache_dir_name: str = ".chameleon", filename: str = "cache.json") -> None:
        self.project_root = project_root.resolve()
        self.cache_dir = self.project_root / cache_dir_name
        self.cache_path = self.cache_dir / filename
        self.framework_fingerprint = _framework_fingerprint()
        self._entries = self._load_entries()

    def get(self, source_path: Path, dependency_hashes: dict[str, str]) -> ModuleAnalysis | None:
        """Return a cached module analysis when dependency hashes still match."""
        entry = self._entries.get(self._cache_key(source_path))
        if entry is None:
            return None
        if entry.get("version") != self.CACHE_VERSION:
            return None
        if entry.get("framework_fingerprint") != self.framework_fingerprint:
            return None
        if entry.get("dependency_hashes") != dependency_hashes:
            return None
        return ModuleAnalysis.from_json_data(entry["analysis"], cache_state="cached")

    def get_method(
        self,
        source_path: Path,
        qualname: str,
        *,
        method_hash: str,
        dependency_slice_hashes: dict[str, str],
    ) -> TestPlan | None:
        """Return one cached method plan when its callable-level inputs still match."""
        entry = self._entries.get(self._cache_key(source_path))
        if entry is None:
            return None
        if entry.get("version") != self.CACHE_VERSION:
            return None
        if entry.get("framework_fingerprint") != self.framework_fingerprint:
            return None
        methods = entry.get("methods")
        if not isinstance(methods, dict):
            return None
        method_entry = methods.get(qualname)
        if not isinstance(method_entry, dict):
            return None
        if method_entry.get("method_hash") != method_hash:
            return None
        if method_entry.get("dependency_slice_hashes") != dependency_slice_hashes:
            return None
        return TestPlan.from_json_data(method_entry["plan"])

    def set(self, analysis: ModuleAnalysis) -> None:
        """Store a module analysis in memory until the cache is saved."""
        self._entries[self._cache_key(Path(analysis.file_path))] = {
            "version": self.CACHE_VERSION,
            "framework_fingerprint": self.framework_fingerprint,
            "dependency_hashes": analysis.dependency_hashes,
            "analysis": analysis.to_json_data(),
            "methods": {
                test_plan.qualname: {
                    "method_hash": test_plan.method_hash,
                    "dependency_slice_hashes": test_plan.dependency_slice_hashes,
                    "plan": test_plan.to_json_data(),
                }
                for test_plan in analysis.test_plans
            },
        }

    def prune(self, source_files: list[Path]) -> None:
        """Remove cache entries for files that are no longer part of the scan."""
        valid_keys = {self._cache_key(source_file) for source_file in source_files}
        self._entries = {
            cache_key: entry
            for cache_key, entry in self._entries.items()
            if cache_key in valid_keys
        }

    def save(self) -> None:
        """Write the cache to disk."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.CACHE_VERSION,
            "framework_fingerprint": self.framework_fingerprint,
            "modules": self._entries,
        }
        self.cache_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def _cache_key(self, source_path: Path) -> str:
        """Return a stable project-relative cache key for a source file."""
        return source_path.resolve().relative_to(self.project_root).as_posix()

    def _load_entries(self) -> dict[str, dict[str, Any]]:
        """Read cache entries from disk when a cache file already exists."""
        if not self.cache_path.exists():
            return {}

        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

        if payload.get("version") != self.CACHE_VERSION:
            return {}
        if payload.get("framework_fingerprint") != self.framework_fingerprint:
            return {}
        modules = payload.get("modules")
        if not isinstance(modules, dict):
            return {}
        return modules
