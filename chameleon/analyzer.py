"""Static analysis helpers used by Chameleon to inspect Python source files.

The analyzer reads Python modules with ``ast`` and extracts enough metadata
to let the generator build meaningful tests:

- which decorated functions should be included
- how their arguments look
- sample inputs inferred from names and annotations
- simple expected outputs for straightforward return expressions
"""

from __future__ import annotations

import ast
from hashlib import sha256
from itertools import islice, product
from pathlib import Path
from typing import Any

from .analysis.common import (
    PROJECT_INDEX_SKIP_DIR_NAMES,
    SAFE_ATTRIBUTE_CALL_NAMES,
    SAFE_CALL_NAMES,
    SAFE_EXCEPTION_NAMES,
    TESTABLE_DECORATOR_NAMES,
    _attribute_path,
    _build_complexity_report,
    _call_target_name,
    _decorator_name,
    _guess_sample_value,
    _helper_identity,
    _strip_docstring,
    _suggest_mock_return_value,
)
from .construction import build_constructor_plan
from .hints import DecoratorHints, parse_decorator_hints
from .signatures import SignatureBuilder
from .analysis.cases import (
    _build_behavior_cases,
    _build_collaborator_scenarios,
    _build_property_cases,
    _merge_hint_cases,
    _select_smoke_inputs,
)
from .analysis.semantics import build_semantic_method, extract_semantic_obligations


def _method_hash(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Return a stable hash for one callable body."""
    digest = sha256()
    digest.update(ast.dump(node, include_attributes=False).encode("utf-8"))
    return digest.hexdigest()


def _should_index_project_file(path: Path) -> bool:
    """Return ``True`` when a file should be part of the project index."""
    if any(part in PROJECT_INDEX_SKIP_DIR_NAMES for part in path.parts):
        return False
    if path.name.startswith("test_"):
        return False
    return True


def _resolve_imported_module_name(current_module_name: str, imported_module: str | None, level: int) -> str | None:
    """Resolve an ``import from`` target into a project-local module name."""
    if level == 0:
        return imported_module

    package_parts = current_module_name.split(".")[:-1]
    anchor_length = max(0, len(package_parts) - (level - 1))
    resolved_parts = package_parts[:anchor_length]
    if imported_module:
        resolved_parts.extend(imported_module.split("."))
    return ".".join(part for part in resolved_parts if part)


def _build_module_function_index(tree: ast.Module, module_name: str) -> dict[str, dict[str, Any]]:
    """Index top-level functions in a module by the names used to call them."""
    return {
        node.name: {
            "identity": _helper_identity(module_name, node.name),
            "module_name": module_name,
            "name": node.name,
            "node": node,
            "available_functions": {},
        }
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _build_imported_local_function_index(
    module_record: dict[str, Any],
    modules: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map imported local helper aliases to their project-local function records."""
    imported_local_functions: dict[str, dict[str, Any]] = {}
    current_module_name = module_record["module_name"]
    tree = module_record["tree"]

    for statement in tree.body:
        if not isinstance(statement, ast.ImportFrom):
            continue

        resolved_module_name = _resolve_imported_module_name(
            current_module_name,
            statement.module,
            statement.level,
        )
        if not resolved_module_name or resolved_module_name not in modules:
            continue

        target_functions = modules[resolved_module_name]["functions"]
        for alias in statement.names:
            if alias.name == "*":
                continue
            if alias.name not in target_functions:
                continue
            imported_local_functions[alias.asname or alias.name] = target_functions[alias.name]

    return imported_local_functions


def _iter_callable_nodes(tree: ast.Module) -> list[dict[str, Any]]:
    """Return top-level functions and class methods as callable analysis units."""
    callable_nodes: list[dict[str, Any]] = []

    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            callable_nodes.append(
                {
                    "node": statement,
                    "owner_name": None,
                    "class_node": None,
                    "is_async": isinstance(statement, ast.AsyncFunctionDef),
                }
            )
            continue

        if not isinstance(statement, ast.ClassDef):
            continue

        for member in statement.body:
            if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            callable_nodes.append(
                {
                    "node": member,
                    "owner_name": statement.name,
                    "class_node": statement,
                    "is_async": isinstance(member, ast.AsyncFunctionDef),
                }
            )

    return callable_nodes


def build_project_index(
    filepaths: list[str | Path],
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Parse project files once and build a lightweight local-function index."""
    root_path = Path(project_root).resolve() if project_root is not None else None
    modules: dict[str, dict[str, Any]] = {}
    syntax_errors: dict[str, SyntaxError] = {}

    for filepath in filepaths:
        source_path = Path(filepath).resolve()
        source = source_path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=str(source_path))
        except SyntaxError as error:
            syntax_errors[str(source_path)] = error
            continue

        module_name = _resolve_module_name(source_path, root_path)
        modules[module_name] = {
            "module_name": module_name,
            "file_path": str(source_path),
            "tree": tree,
            "functions": _build_module_function_index(tree, module_name),
            "imported_local_functions": {},
        }

    for module_record in modules.values():
        imported_local_functions = _build_imported_local_function_index(module_record, modules)
        module_record["imported_local_functions"] = imported_local_functions

        available_functions = {
            **module_record["functions"],
            **imported_local_functions,
        }
        for function_record in module_record["functions"].values():
            function_record["available_functions"] = available_functions

    return {
        "project_root": str(root_path) if root_path is not None else None,
        "modules": modules,
        "syntax_errors": syntax_errors,
    }


def _resolve_module_name(source_path: Path, project_root: Path | None) -> str:
    """Resolve the importable module path for a source file."""
    if project_root is None:
        return source_path.stem

    relative_path = source_path.resolve().relative_to(project_root.resolve())
    if relative_path.name == "__init__.py":
        parts = list(relative_path.parts[:-1])
    else:
        parts = list(relative_path.parts)
        parts[-1] = Path(parts[-1]).stem

    return ".".join(parts) if parts else source_path.stem


def _build_call_graph(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    current_module_name: str,
    module_functions: dict[str, dict[str, Any]],
    imported_local_functions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Describe direct local, builtin, and unresolved calls made by a function."""
    body = _strip_docstring(list(node.body))
    body_nodes = [child for statement in body for child in ast.walk(statement)]
    same_module_calls = []
    project_local_calls = []
    safe_builtin_calls = []
    external_calls = []
    call_sites: list[dict[str, Any]] = []
    for child in body_nodes:
        if not isinstance(child, ast.Call):
            continue
        target_name = _call_target_name(child)
        if target_name is None:
            continue
        patch_path = _attribute_path(child.func)
        if patch_path == "asyncio.sleep":
            safe_builtin_calls.append("asyncio.sleep")
            call_sites.append(
                {
                    "display_name": "asyncio.sleep",
                    "target_name": "asyncio.sleep",
                    "patch_path": None,
                    "category": "safe_builtin",
                    "line": getattr(child, "lineno", None),
                    "module_name": None,
                    "suggested_return_value": None,
                }
            )
        elif isinstance(child.func, ast.Attribute) and target_name in SAFE_ATTRIBUTE_CALL_NAMES:
            safe_builtin_calls.append(target_name)
            call_sites.append(
                {
                    "display_name": target_name,
                    "target_name": target_name,
                    "patch_path": None,
                    "category": "safe_builtin",
                    "line": getattr(child, "lineno", None),
                    "module_name": None,
                    "suggested_return_value": None,
                }
            )
        elif target_name in SAFE_CALL_NAMES or target_name in SAFE_EXCEPTION_NAMES:
            safe_builtin_calls.append(target_name)
            call_sites.append(
                {
                    "display_name": target_name,
                    "target_name": target_name,
                    "patch_path": None,
                    "category": "safe_builtin",
                    "line": getattr(child, "lineno", None),
                    "module_name": None,
                    "suggested_return_value": None,
                }
            )
        elif target_name == node.name or target_name in module_functions:
            same_module_calls.append(target_name)
            call_sites.append(
                {
                    "display_name": target_name,
                    "target_name": target_name,
                    "patch_path": patch_path or target_name,
                    "category": "same_module",
                    "line": getattr(child, "lineno", None),
                    "module_name": current_module_name,
                    "suggested_return_value": _suggest_mock_return_value(target_name),
                }
            )
        elif target_name in imported_local_functions:
            imported_record = imported_local_functions[target_name]
            imported_display = f"{imported_record['module_name']}.{imported_record['name']}"
            if target_name != imported_record["name"]:
                imported_display = f"{target_name} -> {imported_display}"
            project_local_calls.append(imported_display)
            call_sites.append(
                {
                    "display_name": imported_display,
                    "target_name": target_name,
                    "patch_path": patch_path or target_name,
                    "category": "project_local",
                    "line": getattr(child, "lineno", None),
                    "module_name": imported_record["module_name"],
                    "suggested_return_value": _suggest_mock_return_value(imported_record["name"]),
                }
            )
        else:
            display_name = patch_path or target_name
            patchable_path = None
            if patch_path is None and isinstance(child.func, ast.Name):
                patchable_path = target_name
            elif patch_path is not None and patch_path.startswith("self."):
                patchable_path = patch_path
            external_calls.append(display_name)
            call_sites.append(
                {
                    "display_name": display_name,
                    "target_name": target_name,
                    "patch_path": patchable_path,
                    "category": "external",
                    "line": getattr(child, "lineno", None),
                    "module_name": None,
                    "suggested_return_value": _suggest_mock_return_value(target_name),
                }
            )

    unique_same_module_calls = list(dict.fromkeys(same_module_calls))
    unique_project_local_calls = list(dict.fromkeys(project_local_calls))
    unique_safe_builtin_calls = list(dict.fromkeys(safe_builtin_calls))
    unique_external_calls = list(dict.fromkeys(external_calls))
    return {
        "same_module_calls": unique_same_module_calls,
        "project_local_calls": unique_project_local_calls,
        "safe_builtin_calls": unique_safe_builtin_calls,
        "external_calls": unique_external_calls,
        "local_calls": unique_same_module_calls + unique_project_local_calls,
        "local_call_count": len(unique_same_module_calls) + len(unique_project_local_calls),
        "same_module_call_count": len(unique_same_module_calls),
        "project_local_call_count": len(unique_project_local_calls),
        "safe_builtin_call_count": len(unique_safe_builtin_calls),
        "external_call_count": len(unique_external_calls),
        "has_unresolved_calls": bool(unique_external_calls),
        "current_module_name": current_module_name,
        "call_sites": call_sites,
    }


def _callable_dependency_slice_hashes(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    module_functions: dict[str, dict[str, Any]],
    imported_local_functions: dict[str, dict[str, Any]],
    owner_class_node: ast.ClassDef | None = None,
) -> dict[str, str]:
    """Return helper-level dependency hashes used by a callable."""
    dependency_hashes: dict[str, str] = {}
    if owner_class_node is not None:
        init_node = next(
            (
                statement
                for statement in owner_class_node.body
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
                and statement.name == "__init__"
            ),
            None,
        )
        if init_node is not None:
            dependency_hashes[f"constructor:{owner_class_node.name}"] = _method_hash(init_node)
    body = _strip_docstring(list(node.body))
    for child in (grandchild for statement in body for grandchild in ast.walk(statement)):
        if not isinstance(child, ast.Call):
            continue
        target_name = _call_target_name(child)
        if target_name is None:
            continue
        if target_name in module_functions and target_name != node.name:
            helper_record = module_functions[target_name]
            dependency_hashes[helper_record["identity"]] = _method_hash(helper_record["node"])
            continue
        if target_name in imported_local_functions:
            helper_record = imported_local_functions[target_name]
            dependency_hashes[helper_record["identity"]] = _method_hash(helper_record["node"])
    return dependency_hashes


def _analyze_callable_record(
    callable_record: dict[str, Any],
    *,
    signature_builder: SignatureBuilder,
    resolved_module_name: str,
    module_functions: dict[str, dict[str, Any]],
    imported_local_functions: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Analyze one callable record and return legacy planning data."""
    node = callable_record["node"]
    decorators = [name for decorator in node.decorator_list if (name := _decorator_name(decorator))]
    if not TESTABLE_DECORATOR_NAMES.intersection(decorators):
        return None
    decorator_hints = parse_decorator_hints(node.decorator_list, TESTABLE_DECORATOR_NAMES)

    callable_profile = signature_builder.build_profile(
        node,
        owner_name=callable_record["owner_name"],
    )
    constructor_plan = None
    if callable_profile.callable_kind == "instance_method":
        class_node = callable_record["class_node"]
        if class_node is None:
            return None
        constructor_plan = build_constructor_plan(class_node, _guess_sample_value)
        if not constructor_plan.supported:
            return None
    arg_specs = [
        {
            "name": arg.name,
            "annotation": arg.annotation,
            "sample_input": arg.sample_input,
            "kind": arg.kind,
            "render_mode": arg.render_mode,
            "has_default": arg.has_default,
            "default_value": arg.default_value,
        }
        for arg in callable_profile.args
    ]

    function_record = module_functions.get(node.name, {"available_functions": {}})
    complexity = _build_complexity_report(node)
    call_graph = _build_call_graph(
        node,
        resolved_module_name,
        module_functions,
        imported_local_functions,
    )
    behavior_cases, exception_cases, assertion_style, oracle = _build_behavior_cases(
        node,
        arg_specs,
        complexity,
        available_functions=function_record["available_functions"],
    )
    scenario_cases = _build_collaborator_scenarios(
        node,
        arg_specs,
        call_graph,
        available_functions=function_record["available_functions"],
    )
    property_cases = _build_property_cases(
        callable_profile.qualname,
        arg_specs,
        complexity,
        call_graph,
    )
    semantic_method = build_semantic_method(
        node,
        arg_specs,
        call_graph,
        constructor_plan=constructor_plan,
    )
    obligations = extract_semantic_obligations(semantic_method)
    (
        behavior_cases,
        exception_cases,
        property_cases,
        scenario_cases,
        oracle,
        applied_hints,
    ) = _merge_hint_cases(
        behavior_cases,
        exception_cases,
        property_cases,
        scenario_cases,
        decorator_hints,
        call_graph,
        oracle,
    )
    if any(isinstance(case["expected"], float) for case in behavior_cases):
        assertion_style = "approx"
    smoke_inputs = _select_smoke_inputs(arg_specs, decorator_hints)
    dependency_slice_hashes = _callable_dependency_slice_hashes(
        node,
        module_functions,
        imported_local_functions,
        callable_record["class_node"],
    )

    return {
        "name": node.name,
        "qualname": callable_profile.qualname,
        "line": node.lineno,
        "owner_name": callable_profile.owner_name,
        "callable_kind": callable_profile.callable_kind,
        "is_async": callable_profile.is_async,
        "constructor_plan": (
            None
            if constructor_plan is None
            else constructor_plan.to_json_data()
        ),
        "args": arg_specs,
        "decorators": decorators,
        "has_docstring": ast.get_docstring(node) is not None,
        "docstring": ast.get_docstring(node),
        "smoke_inputs": smoke_inputs,
        "behavior_cases": behavior_cases,
        "exception_cases": exception_cases,
        "scenario_cases": scenario_cases,
        "property_cases": property_cases,
        "applied_hints": applied_hints,
        "assertion_style": assertion_style,
        "complexity": complexity,
        "call_graph": call_graph,
        "oracle": oracle,
        "semantic_method": semantic_method.to_json_data(),
        "obligations": [
            obligation.to_json_data()
            for obligation in obligations
        ],
        "method_hash": _method_hash(node),
        "dependency_slice_hashes": dependency_slice_hashes,
    }


def analyze_file(
    filepath: str,
    project_root: str | Path | None = None,
    module_name: str | None = None,
    project_index: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze one Python source file and return Chameleon metadata.

    Parameters
    ----------
    filepath:
        The file to inspect.
    project_root:
        Optional root directory used to resolve dotted module names.
    module_name:
        Optional override for the resolved module name.
    project_index:
        Optional pre-built project index used to resolve project-local helper
        calls across multiple scanned files without reparsing them.

    Returns
    -------
    dict[str, Any]
        A normalized structure describing the module and every decorated
        function that Chameleon found in it.
    """
    source_path = Path(filepath).resolve()
    root_path = Path(project_root).resolve() if project_root is not None else None
    resolved_module_name = module_name or _resolve_module_name(source_path, root_path)

    module_record = None
    if project_index is not None:
        module_record = project_index["modules"].get(resolved_module_name)
        if module_record is None:
            for candidate_module in project_index["modules"].values():
                if Path(candidate_module["file_path"]).resolve() == source_path:
                    module_record = candidate_module
                    resolved_module_name = candidate_module["module_name"]
                    break

    if module_record is None:
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(source_path))
        module_functions = _build_module_function_index(tree, resolved_module_name)
        for function_record in module_functions.values():
            function_record["available_functions"] = module_functions
        imported_local_functions: dict[str, dict[str, Any]] = {}
    else:
        tree = module_record["tree"]
        module_functions = module_record["functions"]
        imported_local_functions = module_record["imported_local_functions"]

    analyzed_functions: list[dict[str, Any]] = []
    signature_builder = SignatureBuilder(_guess_sample_value)

    for callable_record in _iter_callable_nodes(tree):
        analyzed_callable = _analyze_callable_record(
            callable_record,
            signature_builder=signature_builder,
            resolved_module_name=resolved_module_name,
            module_functions=module_functions,
            imported_local_functions=imported_local_functions,
        )
        if analyzed_callable is None:
            continue
        analyzed_functions.append(analyzed_callable)

    return {
        "module_name": resolved_module_name,
        "file_path": str(source_path),
        "functions": analyzed_functions,
    }
