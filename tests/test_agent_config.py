"""Tests for the agent loop's model configuration (M4.9)."""

import structlog

from agent.loop import DEFAULT_MODEL, ObservabilityAgentLoop


def test_default_model_is_current_when_env_unset(monkeypatch) -> None:
    """Without ANTHROPIC_MODEL the loop uses the current model, not the stale one."""
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    loop = ObservabilityAgentLoop(api_key="test-key")
    assert loop.model == DEFAULT_MODEL
    assert loop.model == "claude-opus-5-5"


def test_env_model_overrides_default(monkeypatch) -> None:
    """ANTHROPIC_MODEL selects the model when no explicit model is passed."""
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    loop = ObservabilityAgentLoop(api_key="test-key")
    assert loop.model == "claude-sonnet-5-5"


def test_explicit_model_beats_env(monkeypatch) -> None:
    """A model passed to the constructor wins over the environment."""
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    loop = ObservabilityAgentLoop(api_key="test-key", model="claude-haiku-5-5")
    assert loop.model == "claude-haiku-5-5"


def test_blank_env_model_falls_back(monkeypatch) -> None:
    """An empty or whitespace ANTHROPIC_MODEL (e.g. from .env) is ignored."""
    monkeypatch.setenv("ANTHROPIC_MODEL", "  ")
    loop = ObservabilityAgentLoop(api_key="test-key")
    assert loop.model == DEFAULT_MODEL


def test_init_logs_model_via_structlog(monkeypatch) -> None:
    """Constructing the loop emits a structlog event naming the chosen model."""
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    with structlog.testing.capture_logs() as logs:
        ObservabilityAgentLoop(api_key="test-key")

    assert any(
        entry["event"] == "agent_loop_initialized" and entry["model"] == DEFAULT_MODEL
        for entry in logs
    )
