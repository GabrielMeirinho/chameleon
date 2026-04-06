"""Behavior, scenario, and property case planning."""

from __future__ import annotations

import ast
from itertools import islice, product
from typing import Any

from ..hints import DecoratorHints
from .common import (
    EXACT_MAX_BEHAVIOR_CASES,
    EXACT_MAX_EXCEPTION_CASES,
    SCENARIO_MAX_CASES,
    SCENARIO_MAX_COMBINATIONS,
    UnsupportedExecutionError,
    _candidate_environments,
    _dedupe_behavior_cases,
    _dedupe_exception_cases,
    _dedupe_property_cases,
    _dedupe_scenario_cases,
    _infer_category,
    _name_tokens,
    _scenario_stub_values,
    _slugify_identifier,
    _strip_docstring,
)
from .execution import _execute_atomic_statements


def _build_behavior_cases(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    arg_specs: list[dict[str, Any]],
    complexity: dict[str, Any],
    *,
    available_functions: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, dict[str, Any]]:
    """Build concrete return and exception cases for safe atomic functions."""
    if not complexity["exact_output_allowed"]:
        return [], [], None, {
            "mode": "smoke_fallback",
            "reason": "; ".join(complexity["fallback_reasons"]),
        }

    statements = _strip_docstring(list(node.body))
    if not statements:
        return [], [], None, {
            "mode": "smoke_fallback",
            "reason": "function body is empty after removing the docstring",
        }

    behavior_cases: list[dict[str, Any]] = []
    exception_cases: list[dict[str, Any]] = []
    assertion_style = "exact"
    seen_behavior_signatures: set[tuple[str, str]] = set()
    seen_exception_signatures: set[tuple[str, str]] = set()

    for env in _candidate_environments(arg_specs):
        try:
            outcome = _execute_atomic_statements(
                statements,
                env,
                available_functions=available_functions,
            )
        except UnsupportedExecutionError:
            return [], [], None, {
                "mode": "smoke_fallback",
                "reason": "function body is outside the current atomic path planner",
            }

        inputs = [env[arg_spec["name"]] for arg_spec in arg_specs]
        if outcome["kind"] == "continue":
            continue
        if outcome["kind"] == "return":
            expected = outcome["value"]
            if isinstance(expected, float):
                assertion_style = "approx"
            signature = (repr(inputs), repr(expected))
            if signature in seen_behavior_signatures or len(behavior_cases) >= EXACT_MAX_BEHAVIOR_CASES:
                continue
            seen_behavior_signatures.add(signature)
            behavior_cases.append(
                {
                    "inputs": inputs,
                    "expected": expected,
                }
            )
            continue

        signature = (repr(inputs), outcome["exception_type"])
        if signature in seen_exception_signatures or len(exception_cases) >= EXACT_MAX_EXCEPTION_CASES:
            continue
        seen_exception_signatures.add(signature)
        exception_cases.append(
            {
                "inputs": inputs,
                "exception_type": outcome["exception_type"],
                "exception_message": outcome["exception_message"],
            }
        )

        if (
            len(behavior_cases) >= EXACT_MAX_BEHAVIOR_CASES
            and len(exception_cases) >= EXACT_MAX_EXCEPTION_CASES
        ):
            break

    if not behavior_cases and not exception_cases:
        return [], [], None, {
            "mode": "smoke_fallback",
            "reason": "no deterministic atomic cases could be discovered",
        }

    if exception_cases:
        reason = "exact return and exception paths inferred from an atomic local function"
    else:
        reason = "exact output inferred from an atomic local function"

    return behavior_cases, exception_cases, assertion_style, {
        "mode": "exact",
        "reason": reason,
    }


def _scenario_signature(
    outcome: dict[str, Any],
    call_log: list[dict[str, Any]],
) -> tuple[str, str]:
    """Return a deduplication signature for a collaborator scenario."""
    return (
        repr(outcome),
        repr(
            [
                (
                    entry["patch_path"],
                    len(entry["positional_args"]),
                    tuple(sorted(entry["keyword_args"])),
                )
                for entry in call_log
            ]
        ),
    )


def _build_call_assertions(call_log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse a collaborator call log into stable call assertions."""
    grouped_entries: dict[str, list[dict[str, Any]]] = {}
    for entry in call_log:
        grouped_entries.setdefault(entry["patch_path"], []).append(entry)

    assertions: list[dict[str, Any]] = []
    for patch_path, entries in grouped_entries.items():
        first_entry = entries[0]
        assertions.append(
            {
                "patch_path": patch_path,
                "target_name": first_entry["target_name"],
                "positional_args": first_entry["positional_args"],
                "keyword_args": first_entry["keyword_args"],
                "call_count": len(entries),
            }
        )
    return assertions


def _scenario_name(
    collaborator_returns: dict[str, Any],
    outcome: dict[str, Any],
) -> str:
    """Build a readable scenario name for generated tests."""
    parts: list[str] = []
    for patch_path, value in collaborator_returns.items():
        stub_name = patch_path.split(".")[-1]
        suffix = "sample"
        if value is None:
            suffix = "none"
        elif value is True:
            suffix = "true"
        elif value is False:
            suffix = "false"
        elif isinstance(value, (int, float)):
            suffix = str(value).replace(".", "_")
        parts.append(f"{stub_name}_{suffix}")

    if outcome["kind"] == "raise":
        parts.append(f"raises_{outcome['exception_type']}")
    else:
        parts.append("returns_expected_value")
    return _slugify_identifier("_".join(parts))


def _scenario_description(
    collaborator_returns: dict[str, Any],
    outcome: dict[str, Any],
) -> str:
    """Build a human-readable description for one scenario."""
    collaborator_notes = ", ".join(
        f"{patch_path.split('.')[-1]}={value!r}"
        for patch_path, value in collaborator_returns.items()
    )
    if outcome["kind"] == "raise":
        return (
            "Exercises collaborator values "
            f"{collaborator_notes} and expects {outcome['exception_type']}."
        )
    return (
        "Exercises collaborator values "
        f"{collaborator_notes} and expects a deterministic return value."
    )


def _build_collaborator_scenarios(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    arg_specs: list[dict[str, Any]],
    call_graph: dict[str, Any],
    *,
    available_functions: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Infer collaborator-driven scenarios for service-style functions."""
    statements = _strip_docstring(list(node.body))
    if not statements:
        return []

    mockable_call_sites = [
        call_site
        for call_site in call_graph["call_sites"]
        if call_site["category"] in {"external", "project_local"}
        and call_site.get("patch_path")
    ]
    if not mockable_call_sites:
        return []

    stub_options = [
        [
            (call_site["patch_path"], call_site["target_name"], value)
            for value in _scenario_stub_values(call_site)
        ]
        for call_site in mockable_call_sites
    ]

    seen_signatures: set[tuple[str, str]] = set()
    scenarios: list[dict[str, Any]] = []
    for env in _candidate_environments(arg_specs):
        for combination in islice(product(*stub_options), SCENARIO_MAX_COMBINATIONS):
            collaborator_returns = {
                patch_path: value
                for patch_path, _target_name, value in combination
            }
            collaborator_call_log: list[dict[str, Any]] = []
            try:
                outcome = _execute_atomic_statements(
                    statements,
                    env,
                    available_functions=available_functions,
                    collaborator_returns=collaborator_returns,
                    collaborator_call_log=collaborator_call_log,
                )
            except UnsupportedExecutionError:
                continue

            if outcome["kind"] == "continue":
                continue
            signature = _scenario_signature(outcome, collaborator_call_log)
            if signature in seen_signatures:
                continue
            seen_signatures.add(signature)

            inputs = [env[arg_spec["name"]] for arg_spec in arg_specs]
            scenario = {
                "name": _scenario_name(collaborator_returns, outcome),
                "description": _scenario_description(collaborator_returns, outcome),
                "inputs": inputs,
                "stubs": [
                    {
                        "patch_path": patch_path,
                        "target_name": target_name,
                        "return_value": value,
                    }
                    for patch_path, target_name, value in combination
                ],
                "call_assertions": _build_call_assertions(collaborator_call_log),
                "expected_kind": outcome["kind"],
                "expected_value": outcome.get("value"),
                "expected_exception_type": outcome.get("exception_type"),
                "expected_exception_message": outcome.get("exception_message"),
            }
            scenarios.append(scenario)
            if len(scenarios) >= SCENARIO_MAX_CASES:
                return scenarios

    return scenarios


def _resolve_call_site(target_name: str, call_graph: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve a hinted collaborator target name to a discovered call site."""
    for call_site in call_graph["call_sites"]:
        patch_path = call_site.get("patch_path")
        if not patch_path:
            continue
        if target_name in {patch_path, call_site["target_name"], patch_path.split(".")[-1]}:
            return call_site
    return None


def _build_hinted_behavior_cases(hints: DecoratorHints) -> list[dict[str, Any]]:
    """Convert explicit sample hints with expected values into behavior cases."""
    cases: list[dict[str, Any]] = []
    for sample in hints.samples:
        if "expected" not in sample or sample["expected"] is None:
            continue
        cases.append(
            {
                "inputs": list(sample["args"]),
                "expected": sample["expected"],
            }
        )
    return _dedupe_behavior_cases(cases)


def _build_hinted_exception_cases(hints: DecoratorHints) -> list[dict[str, Any]]:
    """Convert explicit exception hints into exception cases."""
    cases: list[dict[str, Any]] = []
    for raise_hint in hints.raises:
        cases.append(
            {
                "inputs": list(raise_hint["args"]),
                "exception_type": raise_hint["exception"],
                "exception_message": str(raise_hint.get("message") or ""),
            }
        )
    return _dedupe_exception_cases(cases)


def _build_hinted_property_cases(hints: DecoratorHints) -> list[dict[str, Any]]:
    """Convert explicit property hints into property cases."""
    property_cases: list[dict[str, Any]] = []
    for property_hint in hints.properties:
        property_cases.append(
            {
                "kind": property_hint["kind"],
                "description": property_hint["description"],
                "inputs": list(property_hint["args"]),
                "comparison_inputs": (
                    None
                    if property_hint.get("comparison_args") is None
                    else list(property_hint["comparison_args"])
                ),
                "argument_name": property_hint.get("argument_name"),
            }
        )
    return property_cases


def _build_hinted_scenarios(
    hints: DecoratorHints,
    call_graph: dict[str, Any],
) -> list[dict[str, Any]]:
    """Convert explicit scenario hints into scenario cases."""
    scenarios: list[dict[str, Any]] = []
    for index, scenario_hint in enumerate(hints.scenarios, start=1):
        if scenario_hint.get("raises"):
            expected_kind = "raise"
            expected_value = None
            expected_exception_type = scenario_hint["raises"]
            expected_exception_message = scenario_hint.get("message")
        elif "expected" in scenario_hint:
            expected_kind = "return"
            expected_value = scenario_hint.get("expected")
            expected_exception_type = None
            expected_exception_message = None
        else:
            continue

        stubs: list[dict[str, Any]] = []
        for target_name, return_value in scenario_hint["stubs"].items():
            call_site = _resolve_call_site(target_name, call_graph)
            if call_site is None:
                continue
            stubs.append(
                {
                    "patch_path": call_site["patch_path"],
                    "target_name": call_site["target_name"],
                    "return_value": return_value,
                }
            )
        if not stubs:
            continue

        call_assertions: list[dict[str, Any]] = []
        for call_hint in scenario_hint["calls"]:
            target_name = call_hint.get("target")
            if not isinstance(target_name, str):
                continue
            if call_hint.get("not_called"):
                continue
            call_site = _resolve_call_site(target_name, call_graph)
            if call_site is None:
                continue
            call_assertions.append(
                {
                    "patch_path": call_site["patch_path"],
                    "target_name": call_site["target_name"],
                    "positional_args": list(call_hint.get("args", [])),
                    "keyword_args": dict(call_hint.get("kwargs", {})),
                    "call_count": int(call_hint.get("call_count", 1)),
                }
            )

        scenario_name = scenario_hint.get("name") or f"hinted_scenario_{index}"
        scenarios.append(
            {
                "name": _slugify_identifier(str(scenario_name)),
                "description": scenario_hint["description"],
                "inputs": list(scenario_hint["args"]),
                "stubs": stubs,
                "call_assertions": call_assertions,
                "expected_kind": expected_kind,
                "expected_value": expected_value,
                "expected_exception_type": expected_exception_type,
                "expected_exception_message": expected_exception_message,
            }
        )
    return scenarios


def _select_smoke_inputs(
    arg_specs: list[dict[str, Any]],
    hints: DecoratorHints,
) -> list[Any]:
    """Choose representative smoke-test inputs, preferring explicit hints."""
    for sample in hints.samples:
        if len(sample["args"]) == len(arg_specs):
            return list(sample["args"])
    for raise_hint in hints.raises:
        if len(raise_hint["args"]) == len(arg_specs):
            return list(raise_hint["args"])
    for scenario_hint in hints.scenarios:
        if len(scenario_hint["args"]) == len(arg_specs):
            return list(scenario_hint["args"])
    return [arg["sample_input"] for arg in arg_specs]


def _merge_hint_cases(
    inferred_behavior_cases: list[dict[str, Any]],
    inferred_exception_cases: list[dict[str, Any]],
    inferred_property_cases: list[dict[str, Any]],
    inferred_scenario_cases: list[dict[str, Any]],
    hints: DecoratorHints,
    call_graph: dict[str, Any],
    oracle: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], list[str]]:
    """Merge inferred cases with explicit developer hints."""
    hinted_behavior_cases = _build_hinted_behavior_cases(hints)
    hinted_exception_cases = _build_hinted_exception_cases(hints)
    hinted_property_cases = _build_hinted_property_cases(hints)
    hinted_scenario_cases = _build_hinted_scenarios(hints, call_graph)

    merged_behavior_cases = _dedupe_behavior_cases([*hinted_behavior_cases, *inferred_behavior_cases])
    merged_exception_cases = _dedupe_exception_cases([*hinted_exception_cases, *inferred_exception_cases])
    merged_property_cases = (
        _dedupe_property_cases(hinted_property_cases)
        if hinted_property_cases
        else _dedupe_property_cases(inferred_property_cases)
    )
    merged_scenario_cases = (
        _dedupe_scenario_cases(hinted_scenario_cases)
        if hinted_scenario_cases
        else _dedupe_scenario_cases(inferred_scenario_cases)
    )
    applied_hints = hints.applied_labels

    has_explicit_contracts = any(
        [
            hinted_behavior_cases,
            hinted_exception_cases,
            hinted_property_cases,
            hinted_scenario_cases,
        ]
    )
    if has_explicit_contracts:
        label_summary = ", ".join(applied_hints)
        oracle = {
            "mode": "hinted_contract",
            "reason": f"developer-provided {label_summary} hints supplied explicit test contracts",
        }

    return (
        merged_behavior_cases,
        merged_exception_cases,
        merged_property_cases,
        merged_scenario_cases,
        oracle,
        applied_hints,
    )


def _build_property_cases(
    function_name: str,
    arg_specs: list[dict[str, Any]],
    complexity: dict[str, Any],
    call_graph: dict[str, Any],
) -> list[dict[str, Any]]:
    """Infer lightweight property-style fallbacks for non-exact functions."""
    if not complexity["loop_count"] or len(arg_specs) != 1:
        return []

    arg_spec = arg_specs[0]
    category = _infer_category(arg_spec["name"], arg_spec["annotation"])
    lowered_name = function_name.lower()
    name_tokens = _name_tokens(lowered_name)
    properties: list[dict[str, Any]] = []
    base_input = arg_spec["sample_input"]

    if category == "str" and "count" in lowered_name:
        properties.append(
            {
                "kind": "non_negative_result",
                "description": "Count-like functions should not produce negative values.",
                "inputs": [base_input],
                "comparison_inputs": None,
                "argument_name": arg_spec["name"],
            }
        )
        properties.append(
            {
                "kind": "length_upper_bound",
                "description": "Count-like string functions should not exceed the input length.",
                "inputs": [base_input],
                "comparison_inputs": None,
                "argument_name": arg_spec["name"],
            }
        )

    if category == "str":
        if "lower" in call_graph["safe_builtin_calls"] or "casefold" in call_graph["safe_builtin_calls"]:
            properties.append(
                {
                    "kind": "case_insensitive_match",
                    "description": "Case normalization in the implementation suggests case-insensitive behavior.",
                    "inputs": [base_input],
                    "comparison_inputs": [str(base_input).upper()],
                    "argument_name": arg_spec["name"],
                }
            )

        if "strip" in call_graph["safe_builtin_calls"] or "lstrip" in call_graph["safe_builtin_calls"] or "rstrip" in call_graph["safe_builtin_calls"]:
            properties.append(
                {
                    "kind": "trimmed_input_match",
                    "description": "Whitespace trimming in the implementation suggests outer spaces should not change the result.",
                    "inputs": [f"  {base_input}  "],
                    "comparison_inputs": [str(base_input).strip()],
                    "argument_name": arg_spec["name"],
                }
            )

        if name_tokens & {"normalize", "normalized", "slugify", "slug", "clean", "sanitize", "canonicalize"}:
            properties.append(
                {
                    "kind": "idempotent_transform",
                    "description": "Normalization-like transforms should be stable when applied twice.",
                    "inputs": [base_input],
                    "comparison_inputs": None,
                    "argument_name": arg_spec["name"],
                }
            )

    if category == "list" and name_tokens & {"sort", "sorted", "reorder"}:
        properties.append(
            {
                "kind": "length_preserved_result",
                "description": "Reordering-like list transforms should preserve the number of elements.",
                "inputs": [base_input],
                "comparison_inputs": None,
                "argument_name": arg_spec["name"],
            }
        )
        properties.append(
            {
                "kind": "idempotent_transform",
                "description": "Sorting-like transforms should be stable when applied twice.",
                "inputs": [base_input],
                "comparison_inputs": None,
                "argument_name": arg_spec["name"],
            }
        )

    return properties


