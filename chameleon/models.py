"""Structured models used by Chameleon's planning and caching layers.

These dataclasses give the framework a stable internal shape so analysis,
generation, and caching do not need to pass large nested dictionaries around.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def serialize_value(value: Any) -> Any:
    """Convert a Python value into JSON-safe data for cache storage."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [serialize_value(item) for item in value]
    if isinstance(value, tuple):
        return {"__chameleon_type__": "tuple", "items": [serialize_value(item) for item in value]}
    if isinstance(value, set):
        return {"__chameleon_type__": "set", "items": [serialize_value(item) for item in sorted(value, key=repr)]}
    if isinstance(value, dict):
        return {
            "__chameleon_type__": "dict",
            "items": [
                [serialize_value(key), serialize_value(item_value)]
                for key, item_value in value.items()
            ],
        }
    raise TypeError(f"Unsupported cache value type: {type(value).__name__}")


def deserialize_value(value: Any) -> Any:
    """Restore a cached JSON-safe value to its Python form."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [deserialize_value(item) for item in value]
    if isinstance(value, dict):
        value_type = value.get("__chameleon_type__")
        if value_type == "tuple":
            return tuple(deserialize_value(item) for item in value["items"])
        if value_type == "set":
            return set(deserialize_value(item) for item in value["items"])
        if value_type == "dict":
            return {
                deserialize_value(key): deserialize_value(item_value)
                for key, item_value in value["items"]
            }
        return {
            key: deserialize_value(item_value)
            for key, item_value in value.items()
        }
    raise TypeError(f"Unsupported cached value payload: {value!r}")


def _confidence_from_legacy_function(function_data: dict[str, Any]) -> str:
    """Derive a simple confidence label from legacy analyzer metadata."""
    oracle = function_data["oracle"]
    call_graph = function_data["call_graph"]
    applied_hints = set(function_data.get("applied_hints", []))
    if oracle["mode"] == "hinted_contract":
        if applied_hints == {"properties"}:
            return "medium"
        return "high"
    if oracle["mode"] != "exact":
        return "low"
    if call_graph["external_calls"]:
        return "low"
    if call_graph["project_local_calls"]:
        return "medium"
    return "high"


@dataclass(slots=True)
class ArgSpec:
    """Describe one function argument as seen by the analyzer."""

    name: str
    annotation: str | None
    sample_input: Any
    kind: str = "positional_or_keyword"
    render_mode: str = "literal"
    has_default: bool = False
    default_value: Any | None = None

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the argument spec for cache storage."""
        return {
            "name": self.name,
            "annotation": self.annotation,
            "sample_input": serialize_value(self.sample_input),
            "kind": self.kind,
            "render_mode": self.render_mode,
            "has_default": self.has_default,
            "default_value": serialize_value(self.default_value),
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "ArgSpec":
        """Restore an argument spec from cache data."""
        return cls(
            name=data["name"],
            annotation=data.get("annotation"),
            sample_input=deserialize_value(data["sample_input"]),
            kind=data.get("kind", "positional_or_keyword"),
            render_mode=data.get("render_mode", "literal"),
            has_default=data.get("has_default", False),
            default_value=deserialize_value(data.get("default_value")),
        )


@dataclass(slots=True)
class ConstructorPlan:
    """Describe how Chameleon should instantiate an instance-method owner."""

    args: list[ArgSpec]
    attribute_sources: dict[str, str]
    supported: bool = True
    reason: str | None = None

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the constructor plan for cache storage."""
        return {
            "args": [arg.to_json_data() for arg in self.args],
            "attribute_sources": self.attribute_sources,
            "supported": self.supported,
            "reason": self.reason,
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "ConstructorPlan":
        """Restore a constructor plan from cache data."""
        return cls(
            args=[ArgSpec.from_json_data(arg) for arg in data.get("args", [])],
            attribute_sources=dict(data.get("attribute_sources", {})),
            supported=data.get("supported", True),
            reason=data.get("reason"),
        )


@dataclass(slots=True)
class BehaviorCase:
    """Describe one exact-return path discovered for a function."""

    inputs: list[Any]
    expected: Any

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the behavior case for cache storage."""
        return {
            "inputs": serialize_value(self.inputs),
            "expected": serialize_value(self.expected),
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "BehaviorCase":
        """Restore a behavior case from cache data."""
        return cls(
            inputs=list(deserialize_value(data["inputs"])),
            expected=deserialize_value(data["expected"]),
        )


@dataclass(slots=True)
class ExceptionCase:
    """Describe one exact exception path discovered for a function."""

    inputs: list[Any]
    exception_type: str
    exception_message: str

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the exception case for cache storage."""
        return {
            "inputs": serialize_value(self.inputs),
            "exception_type": self.exception_type,
            "exception_message": self.exception_message,
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "ExceptionCase":
        """Restore an exception case from cache data."""
        return cls(
            inputs=list(deserialize_value(data["inputs"])),
            exception_type=data["exception_type"],
            exception_message=data["exception_message"],
        )


@dataclass(slots=True)
class CollaboratorStub:
    """Describe one collaborator replacement used in a generated scenario test."""

    patch_path: str
    target_name: str
    return_value: Any

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the collaborator stub for cache storage."""
        return {
            "patch_path": self.patch_path,
            "target_name": self.target_name,
            "return_value": serialize_value(self.return_value),
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "CollaboratorStub":
        """Restore a collaborator stub from cache data."""
        return cls(
            patch_path=data["patch_path"],
            target_name=data["target_name"],
            return_value=deserialize_value(data["return_value"]),
        )


@dataclass(slots=True)
class CallAssertion:
    """Describe one expected collaborator call discovered during planning."""

    patch_path: str
    target_name: str
    positional_args: list[Any]
    keyword_args: dict[str, Any]
    call_count: int = 1

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the call assertion for cache storage."""
        return {
            "patch_path": self.patch_path,
            "target_name": self.target_name,
            "positional_args": serialize_value(self.positional_args),
            "keyword_args": serialize_value(self.keyword_args),
            "call_count": self.call_count,
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "CallAssertion":
        """Restore a call assertion from cache data."""
        return cls(
            patch_path=data["patch_path"],
            target_name=data["target_name"],
            positional_args=list(deserialize_value(data["positional_args"])),
            keyword_args=dict(deserialize_value(data["keyword_args"])),
            call_count=data.get("call_count", 1),
        )


@dataclass(slots=True)
class ScenarioCase:
    """Describe one collaborator-driven scenario for service-style functions."""

    name: str
    description: str
    inputs: list[Any]
    stubs: list[CollaboratorStub]
    call_assertions: list[CallAssertion]
    expected_kind: str
    expected_value: Any | None = None
    expected_exception_type: str | None = None
    expected_exception_message: str | None = None

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the scenario case for cache storage."""
        return {
            "name": self.name,
            "description": self.description,
            "inputs": serialize_value(self.inputs),
            "stubs": [stub.to_json_data() for stub in self.stubs],
            "call_assertions": [assertion.to_json_data() for assertion in self.call_assertions],
            "expected_kind": self.expected_kind,
            "expected_value": serialize_value(self.expected_value),
            "expected_exception_type": self.expected_exception_type,
            "expected_exception_message": self.expected_exception_message,
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "ScenarioCase":
        """Restore a scenario case from cache data."""
        return cls(
            name=data["name"],
            description=data["description"],
            inputs=list(deserialize_value(data["inputs"])),
            stubs=[CollaboratorStub.from_json_data(stub) for stub in data["stubs"]],
            call_assertions=[
                CallAssertion.from_json_data(assertion)
                for assertion in data["call_assertions"]
            ],
            expected_kind=data["expected_kind"],
            expected_value=deserialize_value(data.get("expected_value")),
            expected_exception_type=data.get("expected_exception_type"),
            expected_exception_message=data.get("expected_exception_message"),
        )


@dataclass(slots=True)
class PropertyCase:
    """Describe one property-based fallback assertion."""

    kind: str
    description: str
    inputs: list[Any]
    comparison_inputs: list[Any] | None = None
    argument_name: str | None = None

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the property case for cache storage."""
        return {
            "kind": self.kind,
            "description": self.description,
            "inputs": serialize_value(self.inputs),
            "comparison_inputs": serialize_value(self.comparison_inputs),
            "argument_name": self.argument_name,
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "PropertyCase":
        """Restore a property case from cache data."""
        comparison_inputs = data.get("comparison_inputs")
        return cls(
            kind=data["kind"],
            description=data["description"],
            inputs=list(deserialize_value(data["inputs"])),
            comparison_inputs=(
                None
                if comparison_inputs is None
                else list(deserialize_value(comparison_inputs))
            ),
            argument_name=data.get("argument_name"),
        )


@dataclass(slots=True)
class OracleDecision:
    """Describe the selected oracle mode for a function."""

    mode: str
    reason: str | None
    confidence: str

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the oracle decision for cache storage."""
        return {
            "mode": self.mode,
            "reason": self.reason,
            "confidence": self.confidence,
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "OracleDecision":
        """Restore an oracle decision from cache data."""
        return cls(
            mode=data["mode"],
            reason=data.get("reason"),
            confidence=data["confidence"],
        )


@dataclass(slots=True)
class ComplexityReport:
    """Describe a function's complexity and exact-inference safety."""

    score: int
    line_span: int
    branch_count: int
    loop_count: int
    call_count: int
    assignment_count: int
    raise_count: int
    return_count: int
    nested_statement_count: int
    call_targets: list[str]
    unsupported_constructs: list[str]
    exact_output_allowed: bool
    fallback_reasons: list[str]

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the complexity report for cache storage."""
        return {
            "score": self.score,
            "line_span": self.line_span,
            "branch_count": self.branch_count,
            "loop_count": self.loop_count,
            "call_count": self.call_count,
            "assignment_count": self.assignment_count,
            "raise_count": self.raise_count,
            "return_count": self.return_count,
            "nested_statement_count": self.nested_statement_count,
            "call_targets": self.call_targets,
            "unsupported_constructs": self.unsupported_constructs,
            "exact_output_allowed": self.exact_output_allowed,
            "fallback_reasons": self.fallback_reasons,
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "ComplexityReport":
        """Restore a complexity report from cache data."""
        return cls(
            score=data["score"],
            line_span=data["line_span"],
            branch_count=data["branch_count"],
            loop_count=data["loop_count"],
            call_count=data["call_count"],
            assignment_count=data["assignment_count"],
            raise_count=data["raise_count"],
            return_count=data["return_count"],
            nested_statement_count=data["nested_statement_count"],
            call_targets=list(data["call_targets"]),
            unsupported_constructs=list(data["unsupported_constructs"]),
            exact_output_allowed=data["exact_output_allowed"],
            fallback_reasons=list(data["fallback_reasons"]),
        )


@dataclass(slots=True)
class CallGraph:
    """Describe the direct call categories discovered for a function."""

    same_module_calls: list[str]
    project_local_calls: list[str]
    safe_builtin_calls: list[str]
    external_calls: list[str]
    local_calls: list[str]
    local_call_count: int
    same_module_call_count: int
    project_local_call_count: int
    safe_builtin_call_count: int
    external_call_count: int
    has_unresolved_calls: bool
    current_module_name: str
    call_sites: list[dict[str, Any]] = field(default_factory=list)

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the call graph for cache storage."""
        return {
            "same_module_calls": self.same_module_calls,
            "project_local_calls": self.project_local_calls,
            "safe_builtin_calls": self.safe_builtin_calls,
            "external_calls": self.external_calls,
            "local_calls": self.local_calls,
            "local_call_count": self.local_call_count,
            "same_module_call_count": self.same_module_call_count,
            "project_local_call_count": self.project_local_call_count,
            "safe_builtin_call_count": self.safe_builtin_call_count,
            "external_call_count": self.external_call_count,
            "has_unresolved_calls": self.has_unresolved_calls,
            "current_module_name": self.current_module_name,
            "call_sites": [
                {
                    "display_name": call_site["display_name"],
                    "target_name": call_site["target_name"],
                    "patch_path": call_site.get("patch_path"),
                    "category": call_site["category"],
                    "suggested_return_value": serialize_value(call_site.get("suggested_return_value")),
                }
                for call_site in self.call_sites
            ],
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "CallGraph":
        """Restore a call graph from cache data."""
        return cls(
            same_module_calls=list(data["same_module_calls"]),
            project_local_calls=list(data["project_local_calls"]),
            safe_builtin_calls=list(data["safe_builtin_calls"]),
            external_calls=list(data["external_calls"]),
            local_calls=list(data["local_calls"]),
            local_call_count=data["local_call_count"],
            same_module_call_count=data["same_module_call_count"],
            project_local_call_count=data["project_local_call_count"],
            safe_builtin_call_count=data["safe_builtin_call_count"],
            external_call_count=data["external_call_count"],
            has_unresolved_calls=data["has_unresolved_calls"],
            current_module_name=data["current_module_name"],
            call_sites=[
                {
                    "display_name": call_site["display_name"],
                    "target_name": call_site["target_name"],
                    "patch_path": call_site.get("patch_path"),
                    "category": call_site["category"],
                    "suggested_return_value": deserialize_value(call_site.get("suggested_return_value")),
                }
                for call_site in data.get("call_sites", [])
            ],
        )


@dataclass(slots=True)
class TestPlan:
    """Describe the generated-test plan for one decorated function."""

    name: str
    qualname: str
    line: int
    owner_name: str | None
    callable_kind: str
    is_async: bool
    constructor_plan: ConstructorPlan | None
    args: list[ArgSpec]
    decorators: list[str]
    has_docstring: bool
    docstring: str | None
    smoke_inputs: list[Any]
    behavior_cases: list[BehaviorCase]
    exception_cases: list[ExceptionCase]
    scenario_cases: list[ScenarioCase]
    property_cases: list[PropertyCase]
    applied_hints: list[str]
    assertion_style: str | None
    complexity: ComplexityReport
    call_graph: CallGraph
    oracle: OracleDecision

    @property
    def source_description(self) -> str:
        """Return a short human-readable description for the plan."""
        if not self.docstring:
            return "No source docstring was provided."
        return self.docstring.strip().splitlines()[0]

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the test plan for cache storage."""
        return {
            "name": self.name,
            "qualname": self.qualname,
            "line": self.line,
            "owner_name": self.owner_name,
            "callable_kind": self.callable_kind,
            "is_async": self.is_async,
            "constructor_plan": (
                None
                if self.constructor_plan is None
                else self.constructor_plan.to_json_data()
            ),
            "args": [arg.to_json_data() for arg in self.args],
            "decorators": self.decorators,
            "has_docstring": self.has_docstring,
            "docstring": self.docstring,
            "smoke_inputs": serialize_value(self.smoke_inputs),
            "behavior_cases": [case.to_json_data() for case in self.behavior_cases],
            "exception_cases": [case.to_json_data() for case in self.exception_cases],
            "scenario_cases": [case.to_json_data() for case in self.scenario_cases],
            "property_cases": [case.to_json_data() for case in self.property_cases],
            "applied_hints": self.applied_hints,
            "assertion_style": self.assertion_style,
            "complexity": self.complexity.to_json_data(),
            "call_graph": self.call_graph.to_json_data(),
            "oracle": self.oracle.to_json_data(),
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any]) -> "TestPlan":
        """Restore a test plan from cache data."""
        return cls(
            name=data["name"],
            qualname=data.get("qualname", data["name"]),
            line=data["line"],
            owner_name=data.get("owner_name"),
            callable_kind=data.get("callable_kind", "function"),
            is_async=data.get("is_async", False),
            constructor_plan=(
                None
                if data.get("constructor_plan") is None
                else ConstructorPlan.from_json_data(data["constructor_plan"])
            ),
            args=[ArgSpec.from_json_data(arg) for arg in data["args"]],
            decorators=list(data["decorators"]),
            has_docstring=data["has_docstring"],
            docstring=data.get("docstring"),
            smoke_inputs=list(deserialize_value(data["smoke_inputs"])),
            behavior_cases=[BehaviorCase.from_json_data(case) for case in data["behavior_cases"]],
            exception_cases=[ExceptionCase.from_json_data(case) for case in data["exception_cases"]],
            scenario_cases=[
                ScenarioCase.from_json_data(case)
                for case in data.get("scenario_cases", [])
            ],
            property_cases=[
                PropertyCase.from_json_data(case)
                for case in data.get("property_cases", [])
            ],
            applied_hints=list(data.get("applied_hints", [])),
            assertion_style=data.get("assertion_style"),
            complexity=ComplexityReport.from_json_data(data["complexity"]),
            call_graph=CallGraph.from_json_data(data["call_graph"]),
            oracle=OracleDecision.from_json_data(data["oracle"]),
        )

    @classmethod
    def from_legacy_dict(cls, data: dict[str, Any]) -> "TestPlan":
        """Build a structured test plan from legacy analyzer output."""
        return cls(
            name=data["name"],
            qualname=data.get("qualname", data["name"]),
            line=data["line"],
            owner_name=data.get("owner_name"),
            callable_kind=data.get("callable_kind", "function"),
            is_async=data.get("is_async", False),
            constructor_plan=(
                None
                if data.get("constructor_plan") is None
                else ConstructorPlan.from_json_data(data["constructor_plan"])
            ),
            args=[
                ArgSpec(
                    name=arg["name"],
                    annotation=arg.get("annotation"),
                    sample_input=arg["sample_input"],
                    kind=arg.get("kind", "positional_or_keyword"),
                    render_mode=arg.get("render_mode", "literal"),
                    has_default=arg.get("has_default", False),
                    default_value=arg.get("default_value"),
                )
                for arg in data["args"]
            ],
            decorators=list(data["decorators"]),
            has_docstring=data["has_docstring"],
            docstring=data.get("docstring"),
            smoke_inputs=list(data["smoke_inputs"]),
            behavior_cases=[
                BehaviorCase(inputs=list(case["inputs"]), expected=case["expected"])
                for case in data["behavior_cases"]
            ],
            exception_cases=[
                ExceptionCase(
                    inputs=list(case["inputs"]),
                    exception_type=case["exception_type"],
                    exception_message=case["exception_message"],
                )
                for case in data.get("exception_cases", [])
            ],
            scenario_cases=[
                ScenarioCase.from_json_data(case)
                for case in data.get("scenario_cases", [])
            ],
            property_cases=[
                PropertyCase.from_json_data(case)
                for case in data.get("property_cases", [])
            ],
            applied_hints=list(data.get("applied_hints", [])),
            assertion_style=data.get("assertion_style"),
            complexity=ComplexityReport.from_json_data(data["complexity"]),
            call_graph=CallGraph.from_json_data(data["call_graph"]),
            oracle=OracleDecision(
                mode=data["oracle"]["mode"],
                reason=data["oracle"].get("reason"),
                confidence=_confidence_from_legacy_function(data),
            ),
        )


@dataclass(slots=True)
class ModuleAnalysis:
    """Describe all generated-test plans for one analyzed source module."""

    module_name: str
    file_path: str
    test_plans: list[TestPlan]
    source_hash: str
    dependency_hashes: dict[str, str] = field(default_factory=dict)
    cache_state: str = "fresh"

    @property
    def function_count(self) -> int:
        """Return the number of decorated functions in this module."""
        return len(self.test_plans)

    def to_json_data(self) -> dict[str, Any]:
        """Serialize the module analysis for cache storage."""
        return {
            "module_name": self.module_name,
            "file_path": self.file_path,
            "test_plans": [plan.to_json_data() for plan in self.test_plans],
            "source_hash": self.source_hash,
            "dependency_hashes": self.dependency_hashes,
        }

    def to_legacy_dict(self) -> dict[str, Any]:
        """Expose a compatibility dictionary for legacy public APIs."""
        return {
            "module_name": self.module_name,
            "file_path": self.file_path,
            "functions": [
                {
                    "name": plan.name,
                    "qualname": plan.qualname,
                    "line": plan.line,
                    "owner_name": plan.owner_name,
                    "callable_kind": plan.callable_kind,
                    "is_async": plan.is_async,
                    "constructor_plan": (
                        None
                        if plan.constructor_plan is None
                        else plan.constructor_plan.to_json_data()
                    ),
                    "args": [
                        {
                            "name": arg.name,
                            "annotation": arg.annotation,
                            "sample_input": arg.sample_input,
                            "kind": arg.kind,
                            "render_mode": arg.render_mode,
                            "has_default": arg.has_default,
                            "default_value": arg.default_value,
                        }
                        for arg in plan.args
                    ],
                    "decorators": plan.decorators,
                    "has_docstring": plan.has_docstring,
                    "docstring": plan.docstring,
                    "smoke_inputs": plan.smoke_inputs,
                    "behavior_cases": [
                        {
                            "inputs": case.inputs,
                            "expected": case.expected,
                        }
                        for case in plan.behavior_cases
                    ],
                    "exception_cases": [
                        {
                            "inputs": case.inputs,
                            "exception_type": case.exception_type,
                            "exception_message": case.exception_message,
                        }
                        for case in plan.exception_cases
                    ],
                    "scenario_cases": [
                        case.to_json_data()
                        for case in plan.scenario_cases
                    ],
                    "property_cases": [
                        case.to_json_data()
                        for case in plan.property_cases
                    ],
                    "applied_hints": plan.applied_hints,
                    "assertion_style": plan.assertion_style,
                    "complexity": plan.complexity.to_json_data(),
                    "call_graph": plan.call_graph.to_json_data(),
                    "oracle": plan.oracle.to_json_data(),
                }
                for plan in self.test_plans
            ],
        }

    @classmethod
    def from_json_data(cls, data: dict[str, Any], *, cache_state: str = "cached") -> "ModuleAnalysis":
        """Restore a module analysis from cache data."""
        return cls(
            module_name=data["module_name"],
            file_path=data["file_path"],
            test_plans=[TestPlan.from_json_data(plan) for plan in data["test_plans"]],
            source_hash=data["source_hash"],
            dependency_hashes=dict(data.get("dependency_hashes", {})),
            cache_state=cache_state,
        )

    @classmethod
    def from_legacy_dict(
        cls,
        data: dict[str, Any],
        *,
        source_hash: str,
        dependency_hashes: dict[str, str],
        cache_state: str = "fresh",
    ) -> "ModuleAnalysis":
        """Build a structured module analysis from legacy analyzer output."""
        return cls(
            module_name=data["module_name"],
            file_path=data["file_path"],
            test_plans=[TestPlan.from_legacy_dict(function_data) for function_data in data["functions"]],
            source_hash=source_hash,
            dependency_hashes=dependency_hashes,
            cache_state=cache_state,
        )
