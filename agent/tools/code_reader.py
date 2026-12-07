"""``read_code`` — a sandboxed, line-ranged read of the agent's repo (M5.8).

The model may ask to see the suspect code, but it may not wander the host
filesystem: every path resolves inside the repo root, or the call fails.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agent.tools.base import ToolError, ToolResult
from agent.tools.redaction import REDACTED, is_secret_key
from agent.tools.tool_logging import logged_tool

PROJECT_ROOT = Path(__file__).resolve().parents[2]
"""Repo root: ``<repo>/agent/tools/code_reader.py`` -> ``<repo>``."""

MAX_LINES = 400
"""Cap on returned lines: enough for a module, small enough for the context."""

_ENV_PLACEHOLDERS = frozenset({".env.example", ".env.sample", ".env.template"})
_ENV_ASSIGNMENT = re.compile(
    r"^(?P<prefix>\s*(?:export\s+)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.*)$"
)
_ASSIGNMENT = re.compile(
    r"^(?P<prefix>\s*(?:-\s+|export\s+)?)(?P<quote>[\"']?)"
    r"(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)(?P=quote)"
    r"(?P<separator>\s*[:=]\s*)(?P<value>.*)$"
)


@dataclass(frozen=True)
class CodeLine:
    """One numbered line of source.

    Attributes:
        number: The 1-indexed line number in the file.
        text: The line's text, without its newline.
    """

    number: int
    text: str


@dataclass(frozen=True)
class CodeRead:
    """A repo-relative file read plus the range that was returned.

    Attributes:
        path: The normalized repo-relative POSIX path that was read.
        start_line: The first returned line number.
        end_line: The last returned line number (0 for an empty file).
        total_lines: How many lines the whole file has.
        lines: The returned lines, in file order.
        redacted: True when any returned value was masked as secret-looking.
    """

    path: str
    start_line: int
    end_line: int
    total_lines: int
    lines: tuple[CodeLine, ...]
    redacted: bool = False


@logged_tool("read_code")
def read_code(
    path: str,
    start_line: int = 1,
    end_line: int | None = None,
    *,
    repo_root: Path | None = None,
) -> ToolResult[CodeRead]:
    """Read a line range from a file inside the agent's repo.

    Args:
        path: A repo-relative path using forward slashes, for example
            ``"agent/loop.py"``.
        start_line: First line to return, 1-indexed.
        end_line: Last line to return, inclusive; ``None`` means end of file.
        repo_root: Root the path resolves against; defaults to the project
            directory. Overridable so tests can use a temporary repo.

    Returns:
        A ``ToolResult`` whose ``data`` holds the numbered lines. Over the
        line cap it returns a stated subset with ``truncated=True``; an
        ``end_line`` past EOF is clamped, and both cases say so in ``notes``.

    Raises:
        ToolError: The path is empty, absolute, contains ``..`` or a
            backslash, resolves outside the repo, is missing or not a regular
            file, is not UTF-8, or the line range is invalid.
    """
    if start_line < 1:
        raise ToolError("start_line must be >= 1")
    if end_line is not None and end_line < start_line:
        raise ToolError("end_line must be >= start_line")

    resolved, relative = _resolve(path, repo_root)
    try:
        text = resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"not a UTF-8 text file: {path}") from None
    except OSError as exc:
        raise ToolError(f"could not read {path}: {exc.strerror or exc}") from None

    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return ToolResult(
            data=CodeRead(
                path=relative,
                start_line=start_line,
                end_line=0,
                total_lines=0,
                lines=(),
            ),
            total=0,
            notes=("file is empty",),
        )
    if start_line > total:
        raise ToolError(f"file has {total} lines; start_line {start_line} is past the end")

    last = total if end_line is None else min(end_line, total)
    notes: list[str] = []
    truncated = False

    if end_line is not None and end_line > total:
        notes.append(
            f"end_line {end_line} is past the end of the file ({total} lines); stopped at {total}"
        )
    if last - start_line + 1 > MAX_LINES:
        requested_last = last
        last = start_line + MAX_LINES - 1
        truncated = True
        notes.append(
            f"asked for lines {start_line}-{requested_last} but returned the first "
            f"{MAX_LINES}; call again from line {last + 1}"
        )

    selected = lines[start_line - 1 : last]
    is_env = _is_secret_env_file(resolved)
    redacted = False
    masked: list[str] = []
    for line in selected:
        new_line = _redact_env_line(line) if is_env else _redact_secret_assignment(line)
        redacted = redacted or new_line != line
        masked.append(new_line)
    if is_env:
        redacted = True
        notes.append(".env values are redacted before they reach the model")
    elif redacted:
        notes.append("secret-looking values are redacted before they reach the model")
    selected = masked

    return ToolResult(
        data=CodeRead(
            path=relative,
            start_line=start_line,
            end_line=last,
            total_lines=total,
            lines=tuple(
                CodeLine(number=start_line + index, text=line)
                for index, line in enumerate(selected)
            ),
            redacted=redacted,
        ),
        total=len(selected),
        truncated=truncated,
        notes=tuple(notes),
    )


def _resolve(path: str, repo_root: Path | None) -> tuple[Path, str]:
    """Resolve a repo-relative path, refusing anything that escapes the root.

    Returns:
        The resolved path and its normalized repo-relative POSIX form.

    Raises:
        ToolError: The path is unsafe, missing, outside the root, or not a
            regular file.
    """
    if not path.strip():
        raise ToolError("path must not be empty")
    if "\\" in path:
        raise ToolError("use forward slashes; backslash paths are not allowed")

    rel = PurePosixPath(path)
    if rel.is_absolute():
        raise ToolError("absolute paths are not allowed; use a repo-relative path")
    if ".." in rel.parts:
        raise ToolError("path traversal ('..') is not allowed")

    root = (repo_root or PROJECT_ROOT).resolve()
    try:
        resolved = (root / rel).resolve(strict=True)
    except FileNotFoundError:
        raise ToolError(f"no such file in the repo: {path}") from None
    if not resolved.is_relative_to(root):
        raise ToolError(f"path escapes the repo root: {path}")
    if not resolved.is_file():
        raise ToolError(f"not a regular file: {path}")

    return resolved, resolved.relative_to(root).as_posix()


def _is_secret_env_file(path: Path) -> bool:
    """True when the file is a real ``.env``, not a placeholder example."""
    name = path.name
    if name in _ENV_PLACEHOLDERS:
        return False
    return name == ".env" or name.startswith(".env.") or name.endswith(".env")


def _redact_env_line(line: str) -> str:
    """Mask the value of one ``KEY=VALUE`` line, keeping comments and keys."""
    match = _ENV_ASSIGNMENT.match(line)
    if match is None:
        return line
    return f"{match['prefix']}{match['key']}={REDACTED}"


def _redact_secret_assignment(line: str) -> str:
    """Mask the value of a ``KEY=value`` / ``KEY: value`` line for secret keys.

    Non-assignment lines, non-secret keys, and empty values pass through
    unchanged, so ordinary code and placeholders stay readable.
    """
    match = _ASSIGNMENT.match(line)
    if match is None or not match["value"].strip() or not is_secret_key(match["key"]):
        return line
    quote = match["quote"]
    return f"{match['prefix']}{quote}{match['key']}{quote}{match['separator']}{REDACTED}"
