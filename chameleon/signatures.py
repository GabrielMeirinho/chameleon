"""Signature extraction helpers for functions and decorated methods.

This module keeps argument-shape and callable-shape logic away from the core
analyzer so method support and richer signatures can evolve in a focused place.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any

from .models import ArgSpec


def _safe_literal_value(node: ast.expr | None) -> tuple[bool, Any | None]:
    """Return a literal default value when one can be evaluated safely."""
    if node is None:
        return False, None
    try:
        return True, ast.literal_eval(node)
    except (SyntaxError, ValueError):
        return False, None


@dataclass(slots=True)
class CallableProfile:
    """Describe the callable shape needed for planning and generation."""

    name: str
    qualname: str
    owner_name: str | None
    callable_kind: str
    is_async: bool
    args: list[ArgSpec]

    @property
    def smoke_inputs(self) -> list[Any]:
        """Return ordered sample inputs for invocation rendering."""
        return [arg.sample_input for arg in self.args]


class SignatureBuilder:
    """Build callable profiles for module functions and decorated methods."""

    def __init__(self, sample_value_factory) -> None:
        self.sample_value_factory = sample_value_factory

    def build_profile(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        owner_name: str | None = None,
    ) -> CallableProfile:
        """Return a callable profile for a function or method definition."""
        callable_kind = self._callable_kind(node, owner_name)
        receiver_name = self._receiver_name(callable_kind, node)
        args = self._build_args(node, callable_kind, receiver_name)
        qualname = node.name if owner_name is None else f"{owner_name}.{node.name}"
        return CallableProfile(
            name=node.name,
            qualname=qualname,
            owner_name=owner_name,
            callable_kind=callable_kind,
            is_async=isinstance(node, ast.AsyncFunctionDef),
            args=args,
        )

    def _build_args(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        callable_kind: str,
        receiver_name: str | None,
    ) -> list[ArgSpec]:
        """Convert the AST argument list into ordered argument specs."""
        arguments = node.args
        defaults = [None] * (len(arguments.posonlyargs) + len(arguments.args) - len(arguments.defaults))
        defaults.extend(arguments.defaults)

        combined_args = list(arguments.posonlyargs) + list(arguments.args)
        combined_kinds = (
            ["positional_only"] * len(arguments.posonlyargs)
            + ["positional_or_keyword"] * len(arguments.args)
        )

        arg_specs: list[ArgSpec] = []
        position = 0
        for argument, kind, default_node in zip(combined_args, combined_kinds, defaults, strict=False):
            if argument.arg == receiver_name:
                continue
            annotation = ast.unparse(argument.annotation) if argument.annotation is not None else None
            has_default, default_value = _safe_literal_value(default_node)
            sample_input = self.sample_value_factory(argument.arg, annotation, position, 0)
            arg_specs.append(
                ArgSpec(
                    name=argument.arg,
                    annotation=annotation,
                    sample_input=sample_input,
                    kind=kind,
                    render_mode="literal",
                    has_default=has_default,
                    default_value=default_value,
                )
            )
            position += 1

        for kw_argument, default_node in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=False):
            annotation = ast.unparse(kw_argument.annotation) if kw_argument.annotation is not None else None
            has_default, default_value = _safe_literal_value(default_node)
            sample_input = self.sample_value_factory(kw_argument.arg, annotation, position, 0)
            arg_specs.append(
                ArgSpec(
                    name=kw_argument.arg,
                    annotation=annotation,
                    sample_input=sample_input,
                    kind="keyword_only",
                    render_mode="literal",
                    has_default=has_default,
                    default_value=default_value,
                )
            )
            position += 1

        return arg_specs

    def _callable_kind(self, node: ast.FunctionDef | ast.AsyncFunctionDef, owner_name: str | None) -> str:
        """Classify a callable based on its containing owner and decorators."""
        if owner_name is None:
            return "function"

        decorator_names = {
            decorator.id
            for decorator in node.decorator_list
            if isinstance(decorator, ast.Name)
        }
        if "staticmethod" in decorator_names:
            return "staticmethod"
        if "classmethod" in decorator_names:
            return "classmethod"
        return "instance_method"

    def _receiver_name(self, callable_kind: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
        """Return the implicit receiver name for method callables."""
        if callable_kind == "function" or callable_kind == "staticmethod":
            return None
        if not node.args.args:
            return None
        return node.args.args[0].arg
