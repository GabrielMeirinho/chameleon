"""Semantic IR and obligation extraction for deterministic test planning."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from typing import Any

from ..models import (
    ConstructorPlan,
    FlowNode,
    SemanticAssignment,
    SemanticDependency,
    SemanticGuard,
    SemanticMethod,
    SemanticObligation,
)
from .common import _attribute_path, _call_target_name, _strip_docstring


_OBSERVABILITY_TOKENS = {
    "audit",
    "emit",
    "event",
    "log",
    "logger",
    "metric",
    "publish",
    "record",
    "telemetry",
    "trace",
}
_PERSISTENCE_TOKENS = {
    "create",
    "delete",
    "insert",
    "save",
    "store",
    "update",
    "write",
}
_LOOKUP_TOKENS = {
    "exists",
    "fetch",
    "find",
    "get",
    "load",
    "lookup",
    "read",
}
_TRANSFORM_TOKENS = {
    "build",
    "clean",
    "format",
    "normalize",
    "sanitize",
    "slug",
    "strip",
    "title",
    "transform",
    "trim",
}
_FRAMEWORK_TOKENS = {
    "app",
    "context",
    "framework",
    "http",
    "middleware",
    "request",
    "response",
    "router",
    "session",
}


def _name_tokens(value: str) -> set[str]:
    """Split a string into lowercase identifier-like tokens."""
    return {token for token in re.findall(r"[a-z]+", value.lower()) if token}


def _read_names(node: ast.AST | None) -> list[str]:
    """Return sorted variable names read by an expression or statement."""
    if node is None:
        return []

    names: set[str] = set()

    class ReadNameVisitor(ast.NodeVisitor):
        def visit_Name(self, child: ast.Name) -> None:
            if isinstance(child.ctx, ast.Load):
                names.add(child.id)

    ReadNameVisitor().visit(node)
    return sorted(names)


def _write_targets(statement: ast.stmt) -> list[str]:
    """Return simple variable targets written by a statement."""
    if isinstance(statement, ast.Assign):
        targets: list[str] = []
        for target in statement.targets:
            if isinstance(target, ast.Name):
                targets.append(target.id)
        return targets
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return [statement.target.id]
    if isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
        return [statement.target.id]
    return []


def _extract_call_nodes(node: ast.AST | None) -> list[ast.Call]:
    """Return every call expression contained in a node."""
    if node is None:
        return []
    return [child for child in ast.walk(node) if isinstance(child, ast.Call)]


def _call_target(call: ast.Call) -> str:
    """Return the most useful display target for a call."""
    return _attribute_path(call.func) or _call_target_name(call) or ast.unparse(call.func)


def _call_category(call: ast.Call, call_graph: dict[str, Any]) -> str:
    """Resolve a call into a coarse analyzer category."""
    target = _call_target(call)
    target_name = _call_target_name(call)
    for call_site in call_graph.get("call_sites", []):
        if target == call_site.get("patch_path"):
            return call_site["category"]
        if target_name is not None and target_name == call_site["target_name"]:
            return call_site["category"]
    return "unknown"


def _constructor_render_mode(
    constructor_plan: ConstructorPlan | None,
    attribute_name: str,
) -> str | None:
    """Resolve how a ``self.attribute`` source was classified by constructor planning."""
    if constructor_plan is None:
        return None
    source_name = constructor_plan.attribute_sources.get(attribute_name)
    if source_name is None:
        return None
    for arg in constructor_plan.args:
        if arg.name == source_name:
            return arg.render_mode
    return None


def _dependency_role(target: str, target_name: str) -> str:
    """Infer the semantic role of a call target."""
    tokens = _name_tokens(target_name) | _name_tokens(target)
    if tokens & _OBSERVABILITY_TOKENS:
        return "notification"
    if tokens & _PERSISTENCE_TOKENS:
        return "persistence"
    if tokens & _LOOKUP_TOKENS:
        return "lookup"
    if tokens & _TRANSFORM_TOKENS:
        return "transform"
    return "collaborator"


def _dependency_boundary(
    target: str,
    category: str,
    constructor_plan: ConstructorPlan | None,
) -> str:
    """Classify a call target as local logic vs framework/collaborator boundary."""
    if category in {"same_module", "project_local"}:
        return "application_logic"
    if category == "safe_builtin":
        return "builtin_transform"

    tokens = _name_tokens(target)
    if target.startswith("self."):
        parts = target.split(".")
        if len(parts) > 1:
            render_mode = _constructor_render_mode(constructor_plan, parts[1])
            if render_mode == "mock":
                if tokens & _OBSERVABILITY_TOKENS:
                    return "observability"
                if tokens & _PERSISTENCE_TOKENS:
                    return "persistence"
                return "collaborator"

    if tokens & _OBSERVABILITY_TOKENS:
        return "observability"
    if tokens & _PERSISTENCE_TOKENS:
        return "persistence"
    if tokens & _FRAMEWORK_TOKENS:
        return "framework_glue"
    if tokens & _LOOKUP_TOKENS:
        return "collaborator"
    return "external_boundary"


def _assignment_kind(expression: ast.AST) -> str:
    """Return a coarse semantic kind for an assignment value."""
    if isinstance(expression, ast.Call):
        return "call_result"
    if isinstance(expression, (ast.Dict, ast.List, ast.Set, ast.Tuple)):
        return "collection_literal"
    if isinstance(expression, ast.Constant):
        return "literal"
    if isinstance(expression, ast.Name):
        return "alias"
    return "transform"


def _guard_effect(statements: list[ast.stmt]) -> str | None:
    """Summarize the first visible effect in a branch body."""
    if not statements:
        return "fall_through"
    first = statements[0]
    if isinstance(first, ast.Raise):
        return f"raise {ast.unparse(first.exc) if first.exc is not None else 're-raise'}"
    if isinstance(first, ast.Return):
        return f"return {ast.unparse(first.value) if first.value is not None else 'None'}"
    if isinstance(first, (ast.Assign, ast.AnnAssign)):
        writes = _write_targets(first)
        if writes:
            return f"assign {writes[0]}"
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Call):
        return f"call {_call_target(first.value)}"
    return ast.unparse(first)


def _collect_statement_dependencies(
    statement: ast.stmt,
    call_graph: dict[str, Any],
    constructor_plan: ConstructorPlan | None,
    *,
    assigned_target: str | None = None,
) -> list[SemanticDependency]:
    """Extract semantic dependency records from a statement."""
    dependencies: list[SemanticDependency] = []
    for call in _extract_call_nodes(statement):
        target = _call_target(call)
        target_name = _call_target_name(call) or target.split(".")[-1]
        category = _call_category(call, call_graph)
        dependencies.append(
            SemanticDependency(
                line=getattr(call, "lineno", getattr(statement, "lineno", 0)),
                target=target,
                target_name=target_name,
                source=assigned_target,
                category=category,
                boundary=_dependency_boundary(target, category, constructor_plan),
                role=_dependency_role(target, target_name),
                args=[ast.unparse(argument) for argument in call.args],
                reads=_read_names(call),
            )
        )
    return dependencies


def _collect_assignments(
    statements: list[ast.stmt],
    call_graph: dict[str, Any],
) -> list[SemanticAssignment]:
    """Extract semantic assignment records from a method body."""
    assignments: list[SemanticAssignment] = []
    for statement in ast.walk(ast.Module(body=statements, type_ignores=[])):
        if isinstance(statement, ast.Assign):
            if len(statement.targets) != 1 or not isinstance(statement.targets[0], ast.Name):
                continue
            assignments.append(
                SemanticAssignment(
                    line=statement.lineno,
                    target=statement.targets[0].id,
                    expression=ast.unparse(statement.value),
                    reads=_read_names(statement.value),
                    kind=_assignment_kind(statement.value),
                    dependencies=[_call_target(call) for call in _extract_call_nodes(statement.value)],
                )
            )
            continue
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) and statement.value is not None:
            assignments.append(
                SemanticAssignment(
                    line=statement.lineno,
                    target=statement.target.id,
                    expression=ast.unparse(statement.value),
                    reads=_read_names(statement.value),
                    kind=_assignment_kind(statement.value),
                    dependencies=[_call_target(call) for call in _extract_call_nodes(statement.value)],
                )
            )
            continue
        if isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
            assignments.append(
                SemanticAssignment(
                    line=statement.lineno,
                    target=statement.target.id,
                    expression=ast.unparse(statement.value),
                    reads=_read_names(statement.value),
                    kind="mutation",
                    dependencies=[_call_target(call) for call in _extract_call_nodes(statement.value)],
                )
            )

    unique_assignments: list[SemanticAssignment] = []
    seen_signatures: set[tuple[int, str, str]] = set()
    for assignment in sorted(assignments, key=lambda entry: (entry.line, entry.target)):
        signature = (assignment.line, assignment.target, assignment.expression)
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        unique_assignments.append(assignment)
    return unique_assignments


def _collect_guards(statements: list[ast.stmt]) -> list[SemanticGuard]:
    """Extract semantic guard/branch records from a method body."""
    guards: list[SemanticGuard] = []
    for statement in ast.walk(ast.Module(body=statements, type_ignores=[])):
        if not isinstance(statement, ast.If):
            continue
        guards.append(
            SemanticGuard(
                line=statement.lineno,
                expression=ast.unparse(statement.test),
                reads=_read_names(statement.test),
                truthy_effect=_guard_effect(list(statement.body)),
                falsy_effect=_guard_effect(list(statement.orelse)),
                dependency_targets=[_call_target(call) for call in _extract_call_nodes(statement.test)],
            )
        )
    return sorted(guards, key=lambda guard: guard.line)


def _collect_effects(statements: list[ast.stmt]) -> tuple[list[str], list[str], list[str]]:
    """Extract return, raise, and side-effect summaries from a method body."""
    returns: list[str] = []
    raises: list[str] = []
    effects: list[str] = []
    for statement in ast.walk(ast.Module(body=statements, type_ignores=[])):
        if isinstance(statement, ast.Return):
            returns.append(ast.unparse(statement.value) if statement.value is not None else "None")
            continue
        if isinstance(statement, ast.Raise):
            raises.append(ast.unparse(statement.exc) if statement.exc is not None else "re-raise")
            continue
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            effects.append(ast.unparse(statement.value))
    return sorted(set(returns)), sorted(set(raises)), sorted(set(effects))


def _statement_text(statement: ast.stmt) -> str:
    """Render a compact statement text for flow nodes."""
    try:
        return ast.unparse(statement)
    except ValueError:
        return type(statement).__name__


def _statement_kind(statement: ast.stmt) -> str:
    """Return a stable kind label for CFG nodes."""
    if isinstance(statement, ast.If):
        return "branch"
    if isinstance(statement, (ast.For, ast.While)):
        return "loop"
    if isinstance(statement, ast.Try):
        return "try"
    if isinstance(statement, ast.Return):
        return "return"
    if isinstance(statement, ast.Raise):
        return "raise"
    if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        return "assign"
    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
        return "call"
    return type(statement).__name__.lower()


def _flow_boundary(
    statement: ast.stmt,
    dependencies: list[SemanticDependency],
) -> str | None:
    """Return the dominant boundary for a flow node when available."""
    for dependency in dependencies:
        if dependency.line == getattr(statement, "lineno", -1):
            return dependency.boundary
    return None


def _cfg_for_block(
    statements: list[ast.stmt],
    call_graph: dict[str, Any],
    constructor_plan: ConstructorPlan | None,
    counter: list[int],
    nodes: list[FlowNode],
    *,
    next_node_id: str | None = None,
) -> str | None:
    """Build a lightweight CFG for one statement block."""
    entry_id = next_node_id

    for statement in reversed(statements):
        current_id = f"n{counter[0]}"
        counter[0] += 1
        dependencies = _collect_statement_dependencies(statement, call_graph, constructor_plan)
        reads = _read_names(statement)
        writes = _write_targets(statement)
        dependency_targets = [dependency.target for dependency in dependencies]

        if isinstance(statement, ast.If):
            body_entry = _cfg_for_block(
                list(statement.body),
                call_graph,
                constructor_plan,
                counter,
                nodes,
                next_node_id=entry_id,
            )
            orelse_entry = _cfg_for_block(
                list(statement.orelse),
                call_graph,
                constructor_plan,
                counter,
                nodes,
                next_node_id=entry_id,
            )
            successors = [
                successor
                for successor in [body_entry or entry_id, orelse_entry or entry_id]
                if successor is not None
            ]
        elif isinstance(statement, (ast.For, ast.While)):
            body_entry = _cfg_for_block(
                list(statement.body),
                call_graph,
                constructor_plan,
                counter,
                nodes,
                next_node_id=current_id,
            )
            loop_exit = _cfg_for_block(
                list(statement.orelse),
                call_graph,
                constructor_plan,
                counter,
                nodes,
                next_node_id=entry_id,
            )
            successors = [
                successor
                for successor in [body_entry or current_id, loop_exit or entry_id]
                if successor is not None
            ]
        elif isinstance(statement, ast.Try):
            body_entry = _cfg_for_block(
                list(statement.body),
                call_graph,
                constructor_plan,
                counter,
                nodes,
                next_node_id=entry_id,
            )
            handler_entries = [
                _cfg_for_block(
                    list(handler.body),
                    call_graph,
                    constructor_plan,
                    counter,
                    nodes,
                    next_node_id=entry_id,
                )
                for handler in statement.handlers
            ]
            final_entry = _cfg_for_block(
                list(statement.finalbody),
                call_graph,
                constructor_plan,
                counter,
                nodes,
                next_node_id=entry_id,
            )
            successors = [
                successor
                for successor in [body_entry, *handler_entries, final_entry or entry_id]
                if successor is not None
            ]
        else:
            successors = [] if entry_id is None else [entry_id]

        nodes.append(
            FlowNode(
                node_id=current_id,
                line=getattr(statement, "lineno", 0),
                kind=_statement_kind(statement),
                text=_statement_text(statement),
                reads=reads,
                writes=writes,
                successors=successors,
                boundary=_flow_boundary(statement, dependencies),
                dependency_targets=dependency_targets,
            )
        )
        entry_id = current_id

    return entry_id


def _collect_dependencies(
    statements: list[ast.stmt],
    call_graph: dict[str, Any],
    constructor_plan: ConstructorPlan | None,
) -> list[SemanticDependency]:
    """Extract semantic dependencies across the whole method body."""
    dependencies: list[SemanticDependency] = []
    for statement in statements:
        assigned_target = _write_targets(statement)
        dependencies.extend(
            _collect_statement_dependencies(
                statement,
                call_graph,
                constructor_plan,
                assigned_target=assigned_target[0] if assigned_target else None,
            )
        )
        if isinstance(statement, ast.If):
            dependencies.extend(_collect_dependencies(list(statement.body), call_graph, constructor_plan))
            dependencies.extend(_collect_dependencies(list(statement.orelse), call_graph, constructor_plan))
        elif isinstance(statement, (ast.For, ast.While)):
            dependencies.extend(_collect_dependencies(list(statement.body), call_graph, constructor_plan))
            dependencies.extend(_collect_dependencies(list(statement.orelse), call_graph, constructor_plan))
        elif isinstance(statement, ast.Try):
            dependencies.extend(_collect_dependencies(list(statement.body), call_graph, constructor_plan))
            for handler in statement.handlers:
                dependencies.extend(_collect_dependencies(list(handler.body), call_graph, constructor_plan))
            dependencies.extend(_collect_dependencies(list(statement.finalbody), call_graph, constructor_plan))

    unique_dependencies: list[SemanticDependency] = []
    seen_signatures: set[tuple[int, str, str, str | None]] = set()
    for dependency in sorted(dependencies, key=lambda entry: (entry.line, entry.target)):
        signature = (dependency.line, dependency.target, dependency.role, dependency.source)
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        unique_dependencies.append(dependency)
    return unique_dependencies


def build_semantic_method(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    arg_specs: list[dict[str, Any]],
    call_graph: dict[str, Any],
    *,
    constructor_plan: ConstructorPlan | None = None,
) -> SemanticMethod:
    """Build a semantic IR for one function or method."""
    statements = _strip_docstring(list(node.body))
    assignments = _collect_assignments(statements, call_graph)
    dependencies = _collect_dependencies(statements, call_graph, constructor_plan)
    guards = _collect_guards(statements)
    returns, raises, effects = _collect_effects(statements)

    flow_nodes: list[FlowNode] = []
    counter = [1]
    _cfg_for_block(statements, call_graph, constructor_plan, counter, flow_nodes)
    flow_nodes.sort(key=lambda flow_node: int(flow_node.node_id[1:]))

    read_variables = sorted(
        {
            variable_name
            for flow_node in flow_nodes
            for variable_name in flow_node.reads
        }
    )
    written_variables = sorted(
        {
            variable_name
            for flow_node in flow_nodes
            for variable_name in flow_node.writes
        }
    )

    return SemanticMethod(
        parameters=[arg_spec["name"] for arg_spec in arg_specs],
        assignments=assignments,
        dependencies=dependencies,
        guards=guards,
        returns=returns,
        raises=raises,
        effects=effects,
        flow_nodes=flow_nodes,
        read_variables=read_variables,
        written_variables=written_variables,
    )


def _assignment_lookup(semantic_method: SemanticMethod) -> dict[str, SemanticAssignment]:
    """Return the last known assignment per variable name."""
    lookup: dict[str, SemanticAssignment] = {}
    for assignment in semantic_method.assignments:
        lookup[assignment.target] = assignment
    return lookup


def _obligation_priority(kind: str, dependency: SemanticDependency | None = None) -> str:
    """Return a stable priority label for an obligation."""
    if kind in {"guard_rejection", "branch_path"}:
        return "high"
    if dependency is not None and dependency.boundary in {"persistence", "collaborator"}:
        return "high"
    if kind == "return_value":
        return "medium"
    return "medium"


def _dedupe_obligations(obligations: list[SemanticObligation]) -> list[SemanticObligation]:
    """Remove duplicate obligations while preserving order."""
    deduped: list[SemanticObligation] = []
    seen_signatures: set[tuple[str, str, str, str | None]] = set()
    for obligation in obligations:
        signature = (
            obligation.kind,
            obligation.description,
            obligation.expected,
            obligation.trigger,
        )
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)
        deduped.append(obligation)
    return deduped


def extract_semantic_obligations(semantic_method: SemanticMethod) -> list[SemanticObligation]:
    """Turn semantic IR into deterministic test obligations."""
    obligations: list[SemanticObligation] = []
    assignment_lookup = _assignment_lookup(semantic_method)
    guard_targets_by_read = defaultdict(list)

    for guard in semantic_method.guards:
        for read_name in guard.reads:
            guard_targets_by_read[read_name].append(guard)
        if guard.truthy_effect and guard.truthy_effect.startswith("raise "):
            obligations.append(
                SemanticObligation(
                    obligation_id=f"guard_{guard.line}",
                    kind="guard_rejection",
                    line=guard.line,
                    priority=_obligation_priority("guard_rejection"),
                    description=f"Reject the guarded path when `{guard.expression}` is truthy.",
                    trigger=guard.expression,
                    expected=guard.truthy_effect,
                    dependencies=list(guard.dependency_targets),
                )
            )
            continue
        obligations.append(
            SemanticObligation(
                obligation_id=f"branch_{guard.line}",
                kind="branch_path",
                line=guard.line,
                priority=_obligation_priority("branch_path"),
                description=f"Cover the decision point for `{guard.expression}`.",
                trigger=guard.expression,
                expected=guard.truthy_effect or guard.falsy_effect or "exercise both paths",
                dependencies=list(guard.dependency_targets),
            )
        )

    for dependency in semantic_method.dependencies:
        if dependency.boundary == "builtin_transform":
            continue
        described_args = ", ".join(dependency.args) if dependency.args else "no arguments"
        description = f"Exercise the {dependency.role} boundary `{dependency.target}`."
        expected = f"Call `{dependency.target}` with {described_args}."
        if dependency.source and dependency.source in guard_targets_by_read:
            paired_guards = ", ".join(
                f"`{guard.expression}`" for guard in guard_targets_by_read[dependency.source]
            )
            expected = expected + f" Its result feeds guard(s) {paired_guards}."
        obligations.append(
            SemanticObligation(
                obligation_id=f"dependency_{dependency.line}_{dependency.target_name}",
                kind="dependency_interaction",
                line=dependency.line,
                priority=_obligation_priority("dependency_interaction", dependency),
                description=description,
                trigger=None,
                expected=expected,
                dependencies=[dependency.target],
            )
        )

        for argument in dependency.args:
            if argument not in assignment_lookup:
                continue
            assignment = assignment_lookup[argument]
            if assignment.kind != "collection_literal":
                continue
            obligations.append(
                SemanticObligation(
                    obligation_id=f"payload_{dependency.line}_{assignment.target}",
                    kind="payload_contract",
                    line=assignment.line,
                    priority="high" if dependency.role == "persistence" else "medium",
                    description=f"Verify the payload assigned to `{assignment.target}` before `{dependency.target}`.",
                    trigger=None,
                    expected=f"`{assignment.target}` is built as `{assignment.expression}` and is passed into `{dependency.target}`.",
                    dependencies=[dependency.target],
                )
            )

    for return_expression in semantic_method.returns:
        description = f"Validate the method return path for `{return_expression}`."
        expected = f"Return `{return_expression}`."
        assignment = assignment_lookup.get(return_expression)
        if assignment is not None:
            expected = expected + f" `{return_expression}` comes from `{assignment.expression}`."
        obligations.append(
            SemanticObligation(
                obligation_id=f"return_{_slugify(return_expression)}",
                kind="return_value",
                line=assignment.line if assignment is not None else None,
                priority=_obligation_priority("return_value"),
                description=description,
                trigger=None,
                expected=expected,
                dependencies=list(assignment.dependencies) if assignment is not None else [],
            )
        )

    for raised_expression in semantic_method.raises:
        obligations.append(
            SemanticObligation(
                obligation_id=f"raise_{_slugify(raised_expression)}",
                kind="raised_error",
                line=None,
                priority="high",
                description=f"Validate the raised error path for `{raised_expression}`.",
                trigger=None,
                expected=f"Raise `{raised_expression}`.",
                dependencies=[],
            )
        )

    return _dedupe_obligations(obligations)


def _slugify(value: str) -> str:
    """Convert free-form text into a readable identifier."""
    normalized = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower()
    return normalized or "value"
