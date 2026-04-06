"""Invocation helpers for generated tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..models import TestPlan


def _format_arg_expressions(arg_specs, value_expressions: list[str]) -> str:
    """Render argument expressions using positional and keyword-only metadata."""
    positional_arguments: list[str] = []
    keyword_arguments: list[str] = []
    for arg_spec, value_expression in zip(arg_specs, value_expressions, strict=False):
        if arg_spec.kind == "keyword_only":
            keyword_arguments.append(f"{arg_spec.name}={value_expression}")
        else:
            positional_arguments.append(value_expression)
    return ", ".join(positional_arguments + keyword_arguments)


def _literal_value_expressions(values: list[Any]) -> list[str]:
    """Render literal Python expressions for a list of concrete values."""
    return [repr(value) for value in values]


def _callable_label(test_plan: TestPlan) -> str:
    """Return the most descriptive callable name for comments and headings."""
    return test_plan.qualname


def _test_name_prefix(test_plan: TestPlan) -> str:
    """Return a unique test-name prefix for one callable."""
    return test_plan.qualname.replace(".", "_")


@dataclass(slots=True)
class InvocationContext:
    """Describe how one generated test should invoke a callable."""

    setup_lines: list[str]
    call_expression: str
    constructor_mock_variables: dict[str, str]


def _constructor_mock_var_name(test_plan: TestPlan, arg_name: str) -> str:
    """Return a stable local variable name for one constructor dependency."""
    return f"constructor_{_test_name_prefix(test_plan)}_{arg_name}".replace(".", "_")


def _build_constructor_setup(
    test_plan: TestPlan,
    *,
    module_reference: str = "module",
) -> tuple[list[str], dict[str, str]]:
    """Render subject construction lines for an instance method."""
    constructor_plan = test_plan.constructor_plan
    if constructor_plan is None:
        return [f"    subject = {module_reference}.{test_plan.owner_name}()"], {}

    setup_lines: list[str] = []
    constructor_mock_variables: dict[str, str] = {}
    constructor_value_expressions: list[str] = []
    for arg_spec in constructor_plan.args:
        if arg_spec.render_mode == "mock":
            variable_name = _constructor_mock_var_name(test_plan, arg_spec.name)
            constructor_mock_variables[arg_spec.name] = variable_name
            setup_lines.append(f"    {variable_name} = Mock(name={arg_spec.name!r})")
            constructor_value_expressions.append(variable_name)
            continue

        constructor_value = arg_spec.default_value if arg_spec.has_default else arg_spec.sample_input
        constructor_value_expressions.append(repr(constructor_value))

    rendered_arguments = _format_arg_expressions(
        constructor_plan.args,
        constructor_value_expressions,
    )
    setup_lines.append(f"    subject = {module_reference}.{test_plan.owner_name}({rendered_arguments})")
    return setup_lines, constructor_mock_variables


def _build_invocation_context(
    test_plan: TestPlan,
    value_expressions: list[str],
    *,
    module_reference: str = "module",
) -> InvocationContext:
    """Return setup lines plus the callable expression for a planned invocation."""
    call_arguments = _format_arg_expressions(test_plan.args, value_expressions)
    if test_plan.callable_kind == "function":
        return InvocationContext([], f"{module_reference}.{test_plan.name}({call_arguments})", {})
    if test_plan.callable_kind in {"staticmethod", "classmethod"}:
        return InvocationContext([], f"{module_reference}.{test_plan.owner_name}.{test_plan.name}({call_arguments})", {})

    setup_lines, constructor_mock_variables = _build_constructor_setup(
        test_plan,
        module_reference=module_reference,
    )
    return InvocationContext(
        setup_lines,
        f"subject.{test_plan.name}({call_arguments})",
        constructor_mock_variables,
    )


def _resolve_patch_target(
    test_plan: TestPlan,
    invocation_context: InvocationContext,
    patch_path: str,
) -> tuple[str, str]:
    """Resolve a patch path into an owner expression and attribute name."""
    if patch_path.startswith("self."):
        path_parts = patch_path.split(".")[1:]
        root_attribute = path_parts[0]
        constructor_plan = test_plan.constructor_plan
        source_name = root_attribute
        if constructor_plan is not None:
            source_name = constructor_plan.attribute_sources.get(root_attribute, root_attribute)

        base_expression = invocation_context.constructor_mock_variables.get(
            source_name,
            f"subject.{root_attribute}",
        )
        if len(path_parts) == 1:
            return "subject", root_attribute
        if len(path_parts) == 2:
            return base_expression, path_parts[-1]
        return f"{base_expression}." + ".".join(path_parts[1:-1]), path_parts[-1]

    parts = patch_path.split(".")
    if len(parts) == 1:
        return "module", parts[0]
    return "module." + ".".join(parts[:-1]), parts[-1]


def _render_patch_target_line(
    test_plan: TestPlan,
    invocation_context: InvocationContext,
    patch_path: str,
    mock_name: str,
) -> str:
    """Render one monkeypatch call for a resolved patch target."""
    owner_expression, attribute_name = _resolve_patch_target(
        test_plan,
        invocation_context,
        patch_path,
    )
    return f'    monkeypatch.setattr({owner_expression}, "{attribute_name}", {mock_name})'


def _executed_call_expression(test_plan: TestPlan, call_expression: str) -> str:
    """Wrap a callable expression so async functions execute inside a test."""
    if test_plan.is_async:
        return f"asyncio.run({call_expression})"
    return call_expression


