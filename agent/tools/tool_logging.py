"""One structured log line per tool call (M5.1)."""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable
from functools import wraps
from typing import Any, ParamSpec, TypeVar, cast

import structlog

from agent.tools.base import ToolResult, to_jsonable
from agent.tools.redaction import redact

P = ParamSpec("P")
R = TypeVar("R")

# Plumbing and test seams (HTTP client/transport, injected repo root) stay out of the logs.
_SKIPPED_ARGUMENTS = frozenset({"client", "repo_root", "transport"})

logger = structlog.get_logger(__name__)


def logged_tool(name: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Wrap a tool so every call emits exactly one ``tool_call`` line."""

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            started = time.perf_counter()
            arguments = _tool_arguments(func, args, kwargs)
            try:
                result = cast(R, redact(func(*args, **kwargs)))
            except Exception as exc:
                logger.info(
                    "tool_call",
                    tool=name,
                    args=arguments,
                    duration_ms=_elapsed_ms(started),
                    result_size=0,
                    truncated=False,
                    error=str(exc),
                )
                raise
            logger.info(
                "tool_call",
                tool=name,
                args=arguments,
                duration_ms=_elapsed_ms(started),
                result_size=_result_size(result),
                truncated=bool(getattr(result, "truncated", False)),
            )
            return result

        return wrapper

    return decorator


def _tool_arguments(
    func: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    """Serialize the arguments the model should see, never the HTTP client."""
    bound = inspect.signature(func).bind(*args, **kwargs)
    return redact(
        {
            key: to_jsonable(value)
            for key, value in bound.arguments.items()
            if key not in _SKIPPED_ARGUMENTS
        }
    )


def _result_size(result: Any) -> int:
    return result.total if isinstance(result, ToolResult) else 1


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
