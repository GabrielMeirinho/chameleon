"""Developer hint parsing for ``@testable(...)`` decorators.

Chameleon's first contract-hint layer is intentionally literal-only so the
analyzer can read it directly from source without importing target modules.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class DecoratorHints:
    """Structured hint payload parsed from a testable decorator call."""

    samples: list[dict[str, Any]] = field(default_factory=list)
    raises: list[dict[str, Any]] = field(default_factory=list)
    properties: list[dict[str, Any]] = field(default_factory=list)
    scenarios: list[dict[str, Any]] = field(default_factory=list)

    @property
    def applied_labels(self) -> list[str]:
        """Return a stable summary of which hint categories were present."""
        labels: list[str] = []
        if self.samples:
            labels.append("samples")
        if self.raises:
            labels.append("raises")
        if self.properties:
            labels.append("properties")
        if self.scenarios:
            labels.append("scenarios")
        return labels


def parse_decorator_hints(decorators: list[ast.expr], decorator_names: set[str]) -> DecoratorHints:
    """Parse literal hint metadata from the first matching Chameleon decorator."""
    hints = DecoratorHints()
    for decorator in decorators:
        name = _decorator_name(decorator)
        if name not in decorator_names or not isinstance(decorator, ast.Call):
            continue
        for keyword in decorator.keywords:
            if keyword.arg is None:
                continue
            literal_value = _literal_value(keyword.value)
            if literal_value is None:
                continue
            if keyword.arg == "samples":
                hints.samples.extend(_normalize_samples(literal_value))
            elif keyword.arg == "raises":
                hints.raises.extend(_normalize_raises(literal_value))
            elif keyword.arg == "properties":
                hints.properties.extend(_normalize_properties(literal_value))
            elif keyword.arg == "scenarios":
                hints.scenarios.extend(_normalize_scenarios(literal_value))
        break
    return hints


def _decorator_name(node: ast.expr) -> str | None:
    """Return a decorator's simple name when it can be resolved."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _decorator_name(node.func)
    return None


def _literal_value(node: ast.AST) -> Any | None:
    """Return a literal Python value or ``None`` when parsing is unsafe."""
    try:
        return ast.literal_eval(node)
    except (SyntaxError, ValueError):
        return None


def _as_args(value: Any) -> list[Any]:
    """Normalize positional argument data into a list."""
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _normalize_samples(value: Any) -> list[dict[str, Any]]:
    """Normalize literal sample hints."""
    if not isinstance(value, list):
        return []

    normalized: list[dict[str, Any]] = []
    for entry in value:
        if isinstance(entry, dict):
            args = _as_args(entry.get("args", []))
            normalized.append(
                {
                    "args": args,
                    "expected": entry.get("expected"),
                    "description": entry.get("description"),
                }
            )
            continue
        normalized.append({"args": _as_args(entry), "expected": None, "description": None})
    return normalized


def _normalize_raises(value: Any) -> list[dict[str, Any]]:
    """Normalize explicit exception hints."""
    if not isinstance(value, list):
        return []

    normalized: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        exception_name = entry.get("exception")
        if not isinstance(exception_name, str):
            continue
        normalized.append(
            {
                "args": _as_args(entry.get("args", [])),
                "exception": exception_name,
                "message": entry.get("message"),
                "description": entry.get("description"),
            }
        )
    return normalized


def _normalize_properties(value: Any) -> list[dict[str, Any]]:
    """Normalize property fallback hints."""
    if not isinstance(value, list):
        return []

    normalized: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("kind")
        if not isinstance(kind, str):
            continue
        comparison_args = entry.get("comparison_args")
        normalized.append(
            {
                "kind": kind,
                "description": entry.get("description") or "Developer-provided property hint.",
                "args": _as_args(entry.get("args", [])),
                "comparison_args": None if comparison_args is None else _as_args(comparison_args),
                "argument_name": entry.get("argument_name"),
            }
        )
    return normalized


def _normalize_scenarios(value: Any) -> list[dict[str, Any]]:
    """Normalize explicit collaborator scenario hints."""
    if not isinstance(value, list):
        return []

    normalized: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        stubs = entry.get("stubs", {})
        if not isinstance(stubs, dict):
            continue
        calls = entry.get("calls", [])
        if not isinstance(calls, list):
            calls = []
        normalized.append(
            {
                "name": entry.get("name"),
                "description": entry.get("description") or "Developer-provided scenario.",
                "args": _as_args(entry.get("args", [])),
                "stubs": dict(stubs),
                "calls": [call for call in calls if isinstance(call, dict)],
                "expected": entry.get("expected"),
                "raises": entry.get("raises"),
                "message": entry.get("message"),
            }
        )
    return normalized
