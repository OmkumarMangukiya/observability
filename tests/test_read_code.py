"""Tests for the sandboxed read_code tool (M5.8)."""

from pathlib import Path

import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.code_reader import MAX_LINES, read_code


def _write(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_range_returns_exactly_those_lines(tmp_path: Path) -> None:
    """A 1-indexed inclusive range comes back line for line, with numbers."""
    root = tmp_path / "repo"
    _write(root, "src/app.py", "one\ntwo\nthree\nfour\n")

    result = read_code("src/app.py", 2, 3, repo_root=root)

    assert [(line.number, line.text) for line in result.data.lines] == [
        (2, "two"),
        (3, "three"),
    ]
    assert result.data.path == "src/app.py"
    assert result.data.start_line == 2
    assert result.data.end_line == 3
    assert result.data.total_lines == 4
    assert result.total == 2
    assert result.truncated is False


def test_missing_end_line_reads_to_eof(tmp_path: Path) -> None:
    """The default range starts at line 1 and runs to the end."""
    root = tmp_path / "repo"
    _write(root, "src/app.py", "one\ntwo\nthree\nfour\n")

    result = read_code("src/app.py", 3, repo_root=root)

    assert [line.text for line in result.data.lines] == ["three", "four"]
    assert result.data.end_line == 4


def test_parent_traversal_is_an_error_not_a_read(tmp_path: Path) -> None:
    """``..`` is rejected even when the target exists outside the repo."""
    root = tmp_path / "repo"
    root.mkdir()
    (tmp_path / "outside.txt").write_text("secret\n", encoding="utf-8")

    with pytest.raises(ToolError, match="traversal"):
        read_code("../outside.txt", repo_root=root)


def test_traversal_in_the_middle_is_an_error(tmp_path: Path) -> None:
    """A ``..`` segment anywhere in the path is rejected."""
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, "src/app.py", "one\n")

    with pytest.raises(ToolError, match="traversal"):
        read_code("src/../app.py", repo_root=root)


def test_absolute_path_is_an_error(tmp_path: Path) -> None:
    """The model must give a repo-relative path, never a host absolute path."""
    root = tmp_path / "repo"
    root.mkdir()

    with pytest.raises(ToolError, match="absolute"):
        read_code("/etc/passwd", repo_root=root)


def test_backslash_path_is_rejected(tmp_path: Path) -> None:
    """Windows-style separators are refused; the repo uses Linux paths."""
    root = tmp_path / "repo"
    _write(root, "src/app.py", "one\n")

    with pytest.raises(ToolError, match="forward slashes"):
        read_code("src\\app.py", repo_root=root)


def test_empty_path_is_rejected(tmp_path: Path) -> None:
    """An empty path names nothing."""
    root = tmp_path / "repo"
    root.mkdir()

    with pytest.raises(ToolError, match="empty"):
        read_code("   ", repo_root=root)


def test_symlink_pointing_outside_is_an_error(tmp_path: Path) -> None:
    """Resolving symlinks must not be a way around the root check."""
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n", encoding="utf-8")
    (root / "link.txt").symlink_to(outside)

    with pytest.raises(ToolError, match="escapes the repo root"):
        read_code("link.txt", repo_root=root)


def test_symlink_pointing_inside_still_works(tmp_path: Path) -> None:
    """A symlink that stays inside the repo is a valid file."""
    root = tmp_path / "repo"
    _write(root, "real.txt", "hello\n")
    (root / "alias.txt").symlink_to(root / "real.txt")

    result = read_code("alias.txt", repo_root=root)

    assert [line.text for line in result.data.lines] == ["hello"]


def test_missing_file_and_directory_both_raise(tmp_path: Path) -> None:
    """Only regular files are readable."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pkg").mkdir()

    with pytest.raises(ToolError, match="no such file"):
        read_code("nope.py", repo_root=root)
    with pytest.raises(ToolError, match="not a regular file"):
        read_code("pkg", repo_root=root)


def test_env_values_are_redacted(tmp_path: Path) -> None:
    """A real .env is readable, but its values never reach the model."""
    root = tmp_path / "repo"
    _write(
        root,
        ".env",
        '# local config\nAPI_KEY=sk-live-123\nLOG_LEVEL=debug\n\nexport DB_PASSWORD="hunter2"\n',
    )

    result = read_code(".env", repo_root=root)

    assert [line.text for line in result.data.lines] == [
        "# local config",
        "API_KEY=[REDACTED]",
        "LOG_LEVEL=[REDACTED]",
        "",
        "export DB_PASSWORD=[REDACTED]",
    ]
    assert result.data.redacted is True
    assert any("redacted" in note for note in result.notes)


def test_env_example_keeps_its_placeholders(tmp_path: Path) -> None:
    """.env.example holds placeholders only, so it is not redacted."""
    root = tmp_path / "repo"
    _write(root, ".env.example", "API_KEY=\nLOG_LEVEL=debug\n")

    result = read_code(".env.example", repo_root=root)

    assert [line.text for line in result.data.lines] == ["API_KEY=", "LOG_LEVEL=debug"]
    assert result.data.redacted is False


def test_non_env_config_secrets_are_redacted(tmp_path: Path) -> None:
    """Secret-looking keys are masked in ordinary config files, not just .env."""
    root = tmp_path / "repo"
    _write(
        root,
        "docker-compose.yml",
        "services:\n"
        "  grafana:\n"
        "    environment:\n"
        '      GF_SECURITY_ADMIN_PASSWORD: "admin"\n'
        "      GF_LOG_LEVEL: debug\n",
    )

    result = read_code("docker-compose.yml", repo_root=root)

    assert [line.text for line in result.data.lines] == [
        "services:",
        "  grafana:",
        "    environment:",
        "      GF_SECURITY_ADMIN_PASSWORD: [REDACTED]",
        "      GF_LOG_LEVEL: debug",
    ]
    assert result.data.redacted is True
    assert any("redacted" in note for note in result.notes)


def test_equals_form_secrets_are_redacted(tmp_path: Path) -> None:
    """``KEY = value`` gets the same treatment as ``KEY: value``."""
    root = tmp_path / "repo"
    _write(root, "settings.ini", "api_key = sk-live-123\nlog_level = debug\n")

    result = read_code("settings.ini", repo_root=root)

    assert [line.text for line in result.data.lines] == [
        "api_key = [REDACTED]",
        "log_level = debug",
    ]
    assert result.data.redacted is True


def test_empty_values_are_left_alone(tmp_path: Path) -> None:
    """An empty value holds no secret, so placeholders stay readable."""
    root = tmp_path / "repo"
    _write(root, "settings.ini", "api_key =\nlog_level = debug\n")

    result = read_code("settings.ini", repo_root=root)

    assert [line.text for line in result.data.lines] == ["api_key =", "log_level = debug"]
    assert result.data.redacted is False


def test_non_utf8_file_is_rejected(tmp_path: Path) -> None:
    """Binary data is not code; decoding failure is a clean error."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "blob.bin").write_bytes(b"\xff\xfe\x00\x01")

    with pytest.raises(ToolError, match="UTF-8"):
        read_code("blob.bin", repo_root=root)


def test_empty_file_returns_no_lines(tmp_path: Path) -> None:
    """An empty file is an honest empty result, not a spurious error."""
    root = tmp_path / "repo"
    _write(root, "empty.py", "")

    result = read_code("empty.py", repo_root=root)

    assert result.data.lines == ()
    assert result.data.total_lines == 0
    assert result.total == 0
    assert any("empty" in note for note in result.notes)


def test_start_line_past_eof_names_the_real_length(tmp_path: Path) -> None:
    """A range that starts after the file ends is a correctable error."""
    root = tmp_path / "repo"
    _write(root, "src/app.py", "one\ntwo\n")

    with pytest.raises(ToolError, match="file has 2 lines"):
        read_code("src/app.py", 10, repo_root=root)


def test_end_line_past_eof_clamps_and_says_so(tmp_path: Path) -> None:
    """Overshooting the end is clamped, with the clamp stated in a note."""
    root = tmp_path / "repo"
    _write(root, "src/app.py", "one\ntwo\nthree\n")

    result = read_code("src/app.py", 2, 99, repo_root=root)

    assert [line.text for line in result.data.lines] == ["two", "three"]
    assert result.truncated is False
    assert any("past the end" in note for note in result.notes)


def test_invalid_line_numbers_are_rejected(tmp_path: Path) -> None:
    """Line numbers are 1-indexed and ordered."""
    root = tmp_path / "repo"
    _write(root, "src/app.py", "one\ntwo\n")

    with pytest.raises(ToolError, match="start_line"):
        read_code("src/app.py", 0, repo_root=root)
    with pytest.raises(ToolError, match="end_line"):
        read_code("src/app.py", 2, 1, repo_root=root)


def test_over_cap_returns_a_stated_subset(tmp_path: Path) -> None:
    """More than MAX_LINES is trimmed, but the cut and the next start are stated."""
    root = tmp_path / "repo"
    content = "".join(f"line {number}\n" for number in range(1, 1001))
    _write(root, "big.py", content)

    result = read_code("big.py", 1, 1000, repo_root=root)

    assert len(result.data.lines) == MAX_LINES
    assert result.data.lines[0].text == "line 1"
    assert result.data.end_line == MAX_LINES
    assert result.truncated is True
    assert any(f"first {MAX_LINES}" in note for note in result.notes)
    assert any(f"line {MAX_LINES + 1}" in note for note in result.notes)


def test_one_tool_call_log_per_call_skips_the_test_seam(tmp_path: Path) -> None:
    """One call logs once, without the injected repo root in the arguments."""
    root = tmp_path / "repo"
    _write(root, "src/app.py", "one\ntwo\n")

    with structlog.testing.capture_logs() as logs:
        read_code("src/app.py", 1, 2, repo_root=root)

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["tool"] == "read_code"
    assert calls[0]["args"] == {"path": "src/app.py", "start_line": 1, "end_line": 2}
