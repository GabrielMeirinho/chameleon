"""Constructor planning helpers for decorated instance methods.

This module keeps class-instantiation rules away from the analyzer and
generator so instance-method support can grow without making either of those
modules responsible for constructor heuristics.
"""

from __future__ import annotations

import ast
import re
from typing import Any

from .models import ArgSpec, ConstructorPlan


_PRIMITIVE_ANNOTATION_MARKERS = {
    "bool",
    "dict",
    "float",
    "int",
    "list",
    "set",
    "str",
    "tuple",
}
_DEPENDENCY_NAME_TOKENS = {
    "adapter",
    "api",
    "cache",
    "client",
    "db",
    "engine",
    "formatter",
    "gateway",
    "http",
    "logger",
    "reader",
    "repo",
    "repository",
    "service",
    "session",
    "store",
    "transport",
    "writer",
}


def _safe_literal_value(node: ast.expr | None) -> tuple[bool, Any | None]:
    """Return a literal default value when one can be evaluated safely."""
    if node is None:
        return False, None
    try:
        return True, ast.literal_eval(node)
    except (SyntaxError, ValueError):
        return False, None


def _name_tokens(name: str) -> set[str]:
    """Split a name into lowercase alphabetic tokens for heuristics."""
    return {token for token in re.findall(r"[a-z]+", name.lower()) if token}


def _is_primitive_annotation(annotation: str | None) -> bool:
    """Return whether an annotation clearly looks like a literal-friendly type."""
    lowered = (annotation or "").lower().replace(" ", "")
    return any(marker in lowered for marker in _PRIMITIVE_ANNOTATION_MARKERS)


def _constructor_render_mode(
    arg_name: str,
    annotation: str | None,
    *,
    has_default: bool,
) -> str:
    """Choose whether a constructor argument should use a literal or a mock."""
    if has_default or _is_primitive_annotation(annotation):
        return "literal"

    tokens = _name_tokens(arg_name)
    if tokens & _DEPENDENCY_NAME_TOKENS:
        return "mock"

    if tokens & {"prefix", "suffix", "title", "label", "name", "message", "count", "size"}:
        return "literal"

    return "mock"


def _extract_attribute_sources(init_node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, str]:
    """Map ``self.attribute`` assignments back to constructor parameter names."""
    attribute_sources: dict[str, str] = {}
    for statement in init_node.body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant) and isinstance(statement.value.value, str):
            continue

        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
                and isinstance(statement.value, ast.Name)
            ):
                attribute_sources[target.attr] = statement.value.id
            continue

        if isinstance(statement, ast.AnnAssign):
            target = statement.target
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
                and isinstance(statement.value, ast.Name)
            ):
                attribute_sources[target.attr] = statement.value.id

    return attribute_sources


def build_constructor_plan(class_node: ast.ClassDef, sample_value_factory) -> ConstructorPlan:
    """Return a constructor plan for one class, using mocks when needed."""
    init_node = next(
        (
            statement
            for statement in class_node.body
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name == "__init__"
        ),
        None,
    )
    if init_node is None:
        return ConstructorPlan(args=[], attribute_sources={}, supported=True)

    if init_node.args.vararg or init_node.args.kwarg:
        return ConstructorPlan(
            args=[],
            attribute_sources={},
            supported=False,
            reason="constructor uses *args or **kwargs, which Chameleon cannot instantiate safely yet",
        )

    combined_args = list(init_node.args.posonlyargs) + list(init_node.args.args)
    combined_kinds = (
        ["positional_only"] * len(init_node.args.posonlyargs)
        + ["positional_or_keyword"] * len(init_node.args.args)
    )
    defaults = [None] * (len(combined_args) - len(init_node.args.defaults))
    defaults.extend(init_node.args.defaults)

    constructor_args: list[ArgSpec] = []
    position = 0
    receiver_skipped = False
    for argument, kind, default_node in zip(combined_args, combined_kinds, defaults, strict=False):
        if not receiver_skipped:
            receiver_skipped = True
            continue

        annotation = ast.unparse(argument.annotation) if argument.annotation is not None else None
        has_default, default_value = _safe_literal_value(default_node)
        constructor_args.append(
            ArgSpec(
                name=argument.arg,
                annotation=annotation,
                sample_input=sample_value_factory(argument.arg, annotation, position, 0),
                kind=kind,
                render_mode=_constructor_render_mode(argument.arg, annotation, has_default=has_default),
                has_default=has_default,
                default_value=default_value,
            )
        )
        position += 1

    for kw_argument, default_node in zip(init_node.args.kwonlyargs, init_node.args.kw_defaults, strict=False):
        annotation = ast.unparse(kw_argument.annotation) if kw_argument.annotation is not None else None
        has_default, default_value = _safe_literal_value(default_node)
        constructor_args.append(
            ArgSpec(
                name=kw_argument.arg,
                annotation=annotation,
                sample_input=sample_value_factory(kw_argument.arg, annotation, position, 0),
                kind="keyword_only",
                render_mode=_constructor_render_mode(kw_argument.arg, annotation, has_default=has_default),
                has_default=has_default,
                default_value=default_value,
            )
        )
        position += 1

    return ConstructorPlan(
        args=constructor_args,
        attribute_sources=_extract_attribute_sources(init_node),
        supported=True,
    )
