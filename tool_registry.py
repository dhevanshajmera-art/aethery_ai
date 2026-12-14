"""Permission-aware tool registry for Aethery.

Only explicitly registered handlers can execute. Third-party integrations are
listed as connection-ready but remain disabled until OAuth/API credentials and
provider adapters are configured.
"""
from __future__ import annotations

import ast
import math
import operator

from search_service import search_many

_TOOLS = {}


class ToolError(ValueError):
    pass


class ToolConfirmationRequired(ToolError):
    pass


class ToolUnavailable(ToolError):
    pass


def register_tool(
    name,
    description,
    handler,
    *,
    category="utility",
    enabled=True,
    requires_confirmation=False,
    required_arguments=None
):
    if (
        not name
        or not name.replace("_", "").isalnum()
        or not callable(handler)
    ):
        raise ValueError("Invalid tool registration.")

    _TOOLS[name] = {
        "name": name,
        "description": str(description)[:300],
        "category": category,
        "enabled": bool(enabled),
        "requires_confirmation": bool(requires_confirmation),
        "required_arguments": list(required_arguments or []),
        "handler": handler,
    }


def _calculator(expression):
    if (
        not isinstance(expression, str)
        or not expression.strip()
        or len(expression) > 180
    ):
        raise ToolError(
            "Enter a short arithmetic expression."
        )

    tree = ast.parse(expression, mode="eval")

    operations = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
    }

    unary = {
        ast.UAdd: operator.pos,
        ast.USub: operator.neg,
    }

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)

        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)
        ):
            return node.value

        if (
            isinstance(node, ast.BinOp)
            and type(node.op) in operations
        ):
            left = visit(node.left)
            right = visit(node.right)

            if isinstance(node.op, ast.Pow) and abs(right) > 8:
                raise ToolError("Exponent is too large.")

            result = operations[type(node.op)](
                left,
                right
            )

            if isinstance(result, complex):
                raise ToolError(
                    "Complex-number results are not supported."
                )

            if (
                not math.isfinite(float(result))
                or abs(result) > 1e100
            ):
                raise ToolError(
                    "Calculation result is outside the supported range."
                )

            return result

        if (
            isinstance(node, ast.UnaryOp)
            and type(node.op) in unary
        ):
            return unary[type(node.op)](
                visit(node.operand)
            )

        raise ToolError(
            "Only basic arithmetic is supported; "
            "functions and variables are not allowed."
        )

    try:
        result = visit(tree)

    except ZeroDivisionError as error:
        raise ToolError(
            "Division by zero is not allowed."
        ) from error

    except (
        SyntaxError,
        OverflowError,
        ValueError,
        TypeError
    ) as error:
        if isinstance(error, ToolError):
            raise

        raise ToolError(
            "That arithmetic expression is invalid."
        ) from error

    return {
        "expression": expression,
        "result": result,
    }


def _web_search(arguments, user_id):
    query = arguments.get("query")

    if not isinstance(query, str) or not query.strip():
        raise ToolError("A search query is required.")

    result = search_many(
        [query[:400]],
        depth=(
            "advanced"
            if arguments.get("depth") == "advanced"
            else "basic"
        )
    )

    return {
        "queries": result.get("queries", []),
        "sources": result.get("sources", []),
    }


register_tool(
    "calculator",
    "Safely evaluate a basic arithmetic expression.",
    lambda args, user_id: _calculator(
        args.get("expression")
    ),
    required_arguments=["expression"],
)

register_tool(
    "web_search",
    "Search the web and return source links and excerpts.",
    _web_search,
    category="research",
    required_arguments=["query"],
)


# Connection-ready integrations. Their handlers must be added after OAuth or
# service credentials have been configured; they cannot execute as shipped.
for _name, _desc, _confirm in [
    (
        "gmail_send",
        "Send an email through a connected Gmail account.",
        True,
    ),
    (
        "calendar_create",
        "Create an event in a connected calendar.",
        True,
    ),
    (
        "drive_search",
        "Search files in a connected Google Drive account.",
        False,
    ),
    (
        "github_issue_create",
        "Create an issue in a connected GitHub repository.",
        True,
    ),
]:
    register_tool(
        _name,
        _desc,
        lambda args, user_id: None,
        category="integration",
        enabled=False,
        requires_confirmation=_confirm,
    )


def list_tools():
    return [
        {
            key: value
            for key, value in item.items()
            if key != "handler"
        }
        for item in _TOOLS.values()
    ]


def execute_tool(
    name,
    arguments,
    user_id,
    confirmed=False
):
    item = _TOOLS.get(name)

    if not item:
        raise ToolUnavailable(
            "This tool is not registered."
        )

    if not item["enabled"]:
        raise ToolUnavailable(
            "This integration is not connected yet."
        )

    if item["requires_confirmation"] and not confirmed:
        raise ToolConfirmationRequired(
            "This action requires your confirmation."
        )

    if not isinstance(arguments, dict):
        raise ToolError(
            "Tool arguments must be an object."
        )

    missing = [
        key
        for key in item["required_arguments"]
        if key not in arguments
    ]

    if missing:
        raise ToolError(
            "Missing required argument(s): "
            + ", ".join(missing)
        )

    return item["handler"](arguments, user_id)