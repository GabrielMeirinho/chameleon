"""Bounded AST execution used by the atomic path planner."""

from __future__ import annotations

import ast
from typing import Any

from .common import (
    CAPTURED_RUNTIME_EXCEPTIONS,
    EXACT_MAX_HELPER_DEPTH,
    SAFE_ATTRIBUTE_CALL_NAMES,
    SAFE_CALLS,
    SAFE_EXCEPTION_TYPES,
    UnsupportedExecutionError,
    _attribute_path,
    _build_complexity_report,
    _strip_docstring,
)


def _apply_binary_operator(left: Any, right: Any, operator: ast.operator) -> Any:
    """Apply a supported binary operator to two concrete values."""
    if isinstance(operator, ast.Add):
        return left + right
    if isinstance(operator, ast.Sub):
        return left - right
    if isinstance(operator, ast.Mult):
        return left * right
    if isinstance(operator, ast.Div):
        return left / right
    if isinstance(operator, ast.FloorDiv):
        return left // right
    if isinstance(operator, ast.Mod):
        return left % right
    if isinstance(operator, ast.Pow):
        return left**right
    raise UnsupportedExecutionError("Unsupported binary operator")


def _exception_outcome(exception: BaseException, env: dict[str, Any]) -> dict[str, Any]:
    """Convert a runtime exception into a normalized planner outcome."""
    return {
        "kind": "raise",
        "exception_type": type(exception).__name__,
        "exception_message": str(exception),
        "exception": exception,
        "env": dict(env),
    }


def _eval_or_exception(
    node: ast.AST,
    env: dict[str, Any],
    *,
    available_functions: dict[str, dict[str, Any]] | None,
    helper_stack: tuple[str, ...],
    collaborator_returns: dict[str, Any] | None,
    collaborator_call_log: list[dict[str, Any]] | None,
) -> tuple[bool, Any]:
    """Evaluate an expression or convert supported runtime failures into outcomes."""
    try:
        return True, _safe_eval(
            node,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
    except CAPTURED_RUNTIME_EXCEPTIONS as error:
        return False, _exception_outcome(error, env)


def _handler_matches_exception(handler: ast.ExceptHandler, exception: BaseException) -> bool:
    """Return whether an ``except`` handler can catch an exception instance."""
    if handler.type is None:
        return True
    if isinstance(handler.type, ast.Name):
        exception_type = SAFE_EXCEPTION_TYPES.get(handler.type.id)
        return exception_type is not None and isinstance(exception, exception_type)
    if isinstance(handler.type, ast.Tuple):
        for element in handler.type.elts:
            if not isinstance(element, ast.Name):
                return False
            exception_type = SAFE_EXCEPTION_TYPES.get(element.id)
            if exception_type is not None and isinstance(exception, exception_type):
                return True
        return False
    return False


def _evaluate_safe_exception(
    node: ast.AST | None,
    env: dict[str, Any],
    *,
    available_functions: dict[str, dict[str, Any]] | None,
    helper_stack: tuple[str, ...],
    collaborator_returns: dict[str, Any] | None = None,
    collaborator_call_log: list[dict[str, Any]] | None = None,
) -> BaseException:
    """Evaluate a small set of explicit exception expressions."""
    if node is None:
        raise UnsupportedExecutionError("Bare re-raise statements are not supported")

    if isinstance(node, ast.Name) and node.id in SAFE_EXCEPTION_TYPES:
        return SAFE_EXCEPTION_TYPES[node.id]()

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        exception_name = node.func.id
        if exception_name not in SAFE_EXCEPTION_TYPES or node.keywords:
            raise UnsupportedExecutionError("Unsupported exception call")
        exception_args = [
            _safe_eval(
                argument,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            for argument in node.args
        ]
        return SAFE_EXCEPTION_TYPES[exception_name](*exception_args)

    raise UnsupportedExecutionError("Unsupported exception expression")


def _execute_atomic_statements(
    statements: list[ast.stmt],
    env: dict[str, Any],
    *,
    available_functions: dict[str, dict[str, Any]] | None,
    helper_stack: tuple[str, ...] = (),
    collaborator_returns: dict[str, Any] | None = None,
    collaborator_call_log: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute a tiny statement subset for atomic path planning."""
    index = 0
    current_env = dict(env)

    while index < len(statements):
        statement = statements[index]

        if isinstance(statement, ast.Pass):
            index += 1
            continue

        if isinstance(statement, ast.Expr):
            is_success, expression_or_outcome = _eval_or_exception(
                statement.value,
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if not is_success:
                return expression_or_outcome
            index += 1
            continue

        if isinstance(statement, ast.Assign):
            if len(statement.targets) != 1 or not isinstance(statement.targets[0], ast.Name):
                raise UnsupportedExecutionError("Only simple name assignments are supported")
            is_success, expression_or_outcome = _eval_or_exception(
                statement.value,
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if not is_success:
                return expression_or_outcome
            current_env[statement.targets[0].id] = expression_or_outcome
            index += 1
            continue

        if isinstance(statement, ast.AnnAssign):
            if not isinstance(statement.target, ast.Name) or statement.value is None:
                raise UnsupportedExecutionError("Only simple annotated assignments are supported")
            is_success, expression_or_outcome = _eval_or_exception(
                statement.value,
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if not is_success:
                return expression_or_outcome
            current_env[statement.target.id] = expression_or_outcome
            index += 1
            continue

        if isinstance(statement, ast.AugAssign):
            if not isinstance(statement.target, ast.Name):
                raise UnsupportedExecutionError("Only simple augmented assignments are supported")
            if statement.target.id not in current_env:
                raise UnsupportedExecutionError(f"Unknown variable {statement.target.id!r}")
            is_success, expression_or_outcome = _eval_or_exception(
                statement.value,
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if not is_success:
                return expression_or_outcome
            current_env[statement.target.id] = _apply_binary_operator(
                current_env[statement.target.id],
                expression_or_outcome,
                statement.op,
            )
            index += 1
            continue

        if isinstance(statement, ast.If):
            is_success, condition_or_outcome = _eval_or_exception(
                statement.test,
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if not is_success:
                return condition_or_outcome
            branch_statements = statement.body if condition_or_outcome else statement.orelse
            branch_outcome = _execute_atomic_statements(
                list(branch_statements),
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if branch_outcome["kind"] == "continue":
                current_env = branch_outcome["env"]
                index += 1
                continue
            return branch_outcome

        if isinstance(statement, ast.Try):
            try_outcome = _execute_atomic_statements(
                list(statement.body),
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )

            if try_outcome["kind"] == "raise":
                handled_outcome = None
                exception = try_outcome.get("exception")
                if exception is not None:
                    for handler in statement.handlers:
                        if not _handler_matches_exception(handler, exception):
                            continue
                        handler_env = dict(try_outcome["env"])
                        if handler.name:
                            handler_env[handler.name] = exception
                        handled_outcome = _execute_atomic_statements(
                            list(handler.body),
                            handler_env,
                            available_functions=available_functions,
                            helper_stack=helper_stack,
                            collaborator_returns=collaborator_returns,
                            collaborator_call_log=collaborator_call_log,
                        )
                        break
                active_outcome = handled_outcome or try_outcome
            else:
                active_outcome = try_outcome
                if statement.orelse and active_outcome["kind"] == "continue":
                    active_outcome = _execute_atomic_statements(
                        list(statement.orelse),
                        active_outcome["env"],
                        available_functions=available_functions,
                        helper_stack=helper_stack,
                        collaborator_returns=collaborator_returns,
                        collaborator_call_log=collaborator_call_log,
                    )

            if statement.finalbody:
                final_outcome = _execute_atomic_statements(
                    list(statement.finalbody),
                    active_outcome["env"],
                    available_functions=available_functions,
                    helper_stack=helper_stack,
                    collaborator_returns=collaborator_returns,
                    collaborator_call_log=collaborator_call_log,
                )
                if final_outcome["kind"] != "continue":
                    return final_outcome
                active_outcome = {
                    **active_outcome,
                    "env": final_outcome["env"],
                }

            if active_outcome["kind"] == "continue":
                current_env = active_outcome["env"]
                index += 1
                continue
            return active_outcome

        if isinstance(statement, ast.Return):
            if statement.value is None:
                return {
                    "kind": "return",
                    "value": None,
                    "env": dict(current_env),
                }
            is_success, expression_or_outcome = _eval_or_exception(
                statement.value,
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if not is_success:
                return expression_or_outcome
            return {
                "kind": "return",
                "value": expression_or_outcome,
                "env": dict(current_env),
            }

        if isinstance(statement, ast.Raise):
            exception = _evaluate_safe_exception(
                statement.exc,
                current_env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            return {
                "kind": "raise",
                "exception_type": type(exception).__name__,
                "exception_message": str(exception),
                "exception": exception,
                "env": dict(current_env),
            }

        raise UnsupportedExecutionError(f"Unsupported statement: {type(statement).__name__}")

    return {
        "kind": "continue",
        "env": current_env,
    }


def _evaluate_safe_attribute_call(
    node: ast.Call,
    env: dict[str, Any],
    *,
    available_functions: dict[str, dict[str, Any]] | None,
    helper_stack: tuple[str, ...],
    collaborator_returns: dict[str, Any] | None = None,
    collaborator_call_log: list[dict[str, Any]] | None = None,
) -> Any:
    """Evaluate a small allowlist of safe attribute calls.

    This is intentionally conservative and currently targets common string
    transformations that show up in atomic functions.
    """
    if not isinstance(node.func, ast.Attribute):
        raise UnsupportedExecutionError("Attribute call expected")

    method_name = node.func.attr
    attribute_path = _attribute_path(node.func)
    if attribute_path == "asyncio.sleep":
        if len(node.args) > 1:
            raise UnsupportedExecutionError("Only a single delay argument is supported for asyncio.sleep")
        if node.args:
            delay_success, delay_or_outcome = _eval_or_exception(
                node.args[0],
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if not delay_success:
                raise delay_or_outcome["exception"]
            if delay_or_outcome != 0:
                raise UnsupportedExecutionError("Only zero-delay asyncio.sleep calls are supported")
        result_value = None
        for keyword in node.keywords:
            if keyword.arg == "result":
                result_success, result_or_outcome = _eval_or_exception(
                    keyword.value,
                    env,
                    available_functions=available_functions,
                    helper_stack=helper_stack,
                    collaborator_returns=collaborator_returns,
                    collaborator_call_log=collaborator_call_log,
                )
                if not result_success:
                    raise result_or_outcome["exception"]
                result_value = result_or_outcome
                continue
            raise UnsupportedExecutionError("Unsupported keyword for asyncio.sleep")
        return result_value

    if node.keywords:
        raise UnsupportedExecutionError("Keyword arguments are not supported for safe attribute calls")

    if method_name not in SAFE_ATTRIBUTE_CALL_NAMES:
        raise UnsupportedExecutionError(f"Unsupported attribute call {method_name!r}")

    receiver = _safe_eval(
        node.func.value,
        env,
        available_functions=available_functions,
        helper_stack=helper_stack,
        collaborator_returns=collaborator_returns,
        collaborator_call_log=collaborator_call_log,
    )
    arguments = [
        _safe_eval(
            argument,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        for argument in node.args
    ]

    if not isinstance(receiver, str):
        raise UnsupportedExecutionError("Safe attribute calls currently support string receivers only")
    return getattr(receiver, method_name)(*arguments)
def _evaluate_local_helper_call(
    function_name: str,
    node: ast.Call,
    env: dict[str, Any],
    available_functions: dict[str, dict[str, Any]] | None,
    helper_stack: tuple[str, ...],
    collaborator_returns: dict[str, Any] | None = None,
    collaborator_call_log: list[dict[str, Any]] | None = None,
) -> Any:
    """Evaluate a call to a small local helper when it is safe to inline."""
    if available_functions is None or function_name not in available_functions:
        raise UnsupportedExecutionError(f"Unknown local helper {function_name!r}")
    if node.keywords:
        raise UnsupportedExecutionError("Keyword arguments are not supported for local helper inlining")
    helper_record = available_functions[function_name]
    helper_identity = helper_record["identity"]
    if helper_identity in helper_stack:
        raise UnsupportedExecutionError("Recursive local helper calls are not supported")
    if len(helper_stack) >= EXACT_MAX_HELPER_DEPTH:
        raise UnsupportedExecutionError("Local helper depth limit exceeded")

    helper_node = helper_record["node"]
    helper_available_functions = helper_record.get("available_functions") or {}
    helper_complexity = _build_complexity_report(helper_node)
    if not helper_complexity["exact_output_allowed"]:
        raise UnsupportedExecutionError("Local helper is too complex for exact inlining")

    helper_return_expression = _extract_simple_return_expression(helper_node)
    if helper_return_expression is None:
        raise UnsupportedExecutionError("Local helper is not a simple single-return function")
    if helper_node.args.vararg or helper_node.args.kwarg or helper_node.args.kwonlyargs:
        raise UnsupportedExecutionError("Only positional local helper arguments are supported")
    if len(node.args) != len(helper_node.args.args):
        raise UnsupportedExecutionError("Helper call arity does not match helper definition")

    helper_env: dict[str, Any] = {}
    for argument_node, parameter in zip(node.args, helper_node.args.args, strict=False):
        helper_env[parameter.arg] = _safe_eval(
            argument_node,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )

    return _safe_eval(
        helper_return_expression,
        helper_env,
        available_functions=helper_available_functions,
        helper_stack=helper_stack + (helper_identity,),
        collaborator_returns=collaborator_returns,
        collaborator_call_log=collaborator_call_log,
    )


def _safe_eval(
    node: ast.AST,
    env: dict[str, Any],
    *,
    available_functions: dict[str, dict[str, Any]] | None = None,
    helper_stack: tuple[str, ...] = (),
    collaborator_returns: dict[str, Any] | None = None,
    collaborator_call_log: list[dict[str, Any]] | None = None,
) -> Any:
    """Safely evaluate a small subset of AST expressions.

    This evaluator intentionally supports only a limited set of expression
    forms. That keeps inference predictable and avoids pretending that
    Chameleon understands arbitrary Python behavior.
    """
    if isinstance(node, ast.Constant):
        return node.value

    if isinstance(node, ast.Name):
        if node.id not in env:
            raise UnsupportedExecutionError(f"Unknown variable {node.id!r}")
        return env[node.id]

    if isinstance(node, ast.Await):
        return _safe_eval(
            node.value,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )

    if isinstance(node, ast.List):
        return [
            _safe_eval(
                element,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            for element in node.elts
        ]

    if isinstance(node, ast.Tuple):
        return tuple(
            _safe_eval(
                element,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            for element in node.elts
        )

    if isinstance(node, ast.Set):
        return {
            _safe_eval(
                element,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            for element in node.elts
        }

    if isinstance(node, ast.Dict):
        keys = [
            _safe_eval(
                key,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            for key in node.keys
        ]
        values = [
            _safe_eval(
                value,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            for value in node.values
        ]
        return dict(zip(keys, values, strict=False))

    if isinstance(node, ast.Slice):
        return slice(
            _safe_eval(
                node.lower,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            ) if node.lower is not None else None,
            _safe_eval(
                node.upper,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            ) if node.upper is not None else None,
            _safe_eval(
                node.step,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            ) if node.step is not None else None,
        )

    if isinstance(node, ast.Subscript):
        value = _safe_eval(
            node.value,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        subscript = _safe_eval(
            node.slice,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        if isinstance(value, (str, list, tuple, dict)):
            return value[subscript]
        raise UnsupportedExecutionError("Unsupported subscript receiver")

    if isinstance(node, ast.UnaryOp):
        operand = _safe_eval(
            node.operand,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.Not):
            return not operand
        raise UnsupportedExecutionError("Unsupported unary operator")

    if isinstance(node, ast.BinOp):
        left = _safe_eval(
            node.left,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        right = _safe_eval(
            node.right,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        return _apply_binary_operator(left, right, node.op)

    if isinstance(node, ast.BoolOp):
        values = [
            _safe_eval(
                value,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            for value in node.values
        ]
        if isinstance(node.op, ast.And):
            result = True
            for value in values:
                result = result and value
            return result
        if isinstance(node.op, ast.Or):
            result = False
            for value in values:
                result = result or value
            return result
        raise UnsupportedExecutionError("Unsupported boolean operator")

    if isinstance(node, ast.Compare):
        left = _safe_eval(
            node.left,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        for operator, comparator in zip(node.ops, node.comparators, strict=False):
            right = _safe_eval(
                comparator,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            if isinstance(operator, ast.Eq):
                is_valid = left == right
            elif isinstance(operator, ast.NotEq):
                is_valid = left != right
            elif isinstance(operator, ast.Is):
                is_valid = left is right
            elif isinstance(operator, ast.IsNot):
                is_valid = left is not right
            elif isinstance(operator, ast.Lt):
                is_valid = left < right
            elif isinstance(operator, ast.LtE):
                is_valid = left <= right
            elif isinstance(operator, ast.Gt):
                is_valid = left > right
            elif isinstance(operator, ast.GtE):
                is_valid = left >= right
            else:
                raise UnsupportedExecutionError("Unsupported comparison operator")

            if not is_valid:
                return False
            left = right
        return True

    if isinstance(node, ast.IfExp):
        condition = _safe_eval(
            node.test,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        branch = node.body if condition else node.orelse
        return _safe_eval(
            branch,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )

    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            rendered = _safe_eval(
                value,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            parts.append(str(rendered))
        return "".join(parts)

    if isinstance(node, ast.FormattedValue):
        value = _safe_eval(
            node.value,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )
        if node.conversion == 114:
            value = repr(value)
        elif node.conversion == 97:
            value = ascii(value)
        else:
            value = str(value)

        if node.format_spec is not None:
            spec = _safe_eval(
                node.format_spec,
                env,
                available_functions=available_functions,
                helper_stack=helper_stack,
                collaborator_returns=collaborator_returns,
                collaborator_call_log=collaborator_call_log,
            )
            return format(value, spec)
        return value

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        function_name = node.func.id
        if function_name in SAFE_CALLS and not node.keywords:
            args = [
                _safe_eval(
                    argument,
                    env,
                    available_functions=available_functions,
                    helper_stack=helper_stack,
                    collaborator_returns=collaborator_returns,
                    collaborator_call_log=collaborator_call_log,
                )
                for argument in node.args
            ]
            return SAFE_CALLS[function_name](*args)
        if collaborator_returns is not None:
            call_key = _attribute_path(node.func) or function_name
            if call_key in collaborator_returns or function_name in collaborator_returns:
                resolved_key = call_key if call_key in collaborator_returns else function_name
                args = [
                    _safe_eval(
                        argument,
                        env,
                        available_functions=available_functions,
                        helper_stack=helper_stack,
                        collaborator_returns=collaborator_returns,
                        collaborator_call_log=collaborator_call_log,
                    )
                    for argument in node.args
                ]
                kwargs = {
                    keyword.arg: _safe_eval(
                        keyword.value,
                        env,
                        available_functions=available_functions,
                        helper_stack=helper_stack,
                        collaborator_returns=collaborator_returns,
                        collaborator_call_log=collaborator_call_log,
                    )
                    for keyword in node.keywords
                    if keyword.arg is not None
                }
                if collaborator_call_log is not None:
                    collaborator_call_log.append(
                        {
                            "patch_path": resolved_key,
                            "target_name": function_name,
                            "positional_args": args,
                            "keyword_args": kwargs,
                        }
                    )
                return collaborator_returns[resolved_key]
        return _evaluate_local_helper_call(
            function_name,
            node,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        patch_path = _attribute_path(node.func)
        if collaborator_returns is not None and patch_path in collaborator_returns:
            positional_args = [
                _safe_eval(
                    argument,
                    env,
                    available_functions=available_functions,
                    helper_stack=helper_stack,
                    collaborator_returns=collaborator_returns,
                    collaborator_call_log=collaborator_call_log,
                )
                for argument in node.args
            ]
            keyword_args = {
                keyword.arg: _safe_eval(
                    keyword.value,
                    env,
                    available_functions=available_functions,
                    helper_stack=helper_stack,
                    collaborator_returns=collaborator_returns,
                    collaborator_call_log=collaborator_call_log,
                )
                for keyword in node.keywords
                if keyword.arg is not None
            }
            if collaborator_call_log is not None:
                collaborator_call_log.append(
                    {
                        "patch_path": patch_path,
                        "target_name": node.func.attr,
                        "positional_args": positional_args,
                        "keyword_args": keyword_args,
                    }
                )
            return collaborator_returns[patch_path]
        return _evaluate_safe_attribute_call(
            node,
            env,
            available_functions=available_functions,
            helper_stack=helper_stack,
            collaborator_returns=collaborator_returns,
            collaborator_call_log=collaborator_call_log,
        )

    raise UnsupportedExecutionError(f"Unsupported expression: {ast.dump(node, include_attributes=False)}")


def _extract_simple_return_expression(node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST | None:
    """Extract a simple ``return`` expression from a function body.

    The function must consist of an optional docstring and a single
    ``return`` statement. More complex bodies are ignored so the analyzer
    does not over-claim certainty.
    """
    body = _strip_docstring(list(node.body))
    if len(body) != 1 or not isinstance(body[0], ast.Return) or body[0].value is None:
        return None
    return body[0].value

