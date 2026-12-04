"""
Raw API Loop for the AI Observability Agent.

Implements the direct LLM interaction loop without high-level agent frameworks.
The loop sends observations to the LLM, parses tool-call requests, invokes observability
tools (PromQL, LogQL, TraceQL), feeds back execution results, and terminates with
a structured root-cause incident report.
"""

import os
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
"""Model used when neither the constructor nor ANTHROPIC_MODEL names one."""


class ObservabilityAgentLoop:
    """Core autonomous investigation loop for incident diagnosis."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        max_steps: int = 15,
    ) -> None:
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY")
        env_model = os.getenv("ANTHROPIC_MODEL", "").strip()
        self.model = model or env_model or DEFAULT_MODEL
        self.max_steps = max_steps
        self.messages: list[dict[str, Any]] = []
        logger.info("agent_loop_initialized", model=self.model, max_steps=max_steps)

    def run_investigation(self, alert_context: dict[str, Any]) -> dict[str, Any]:
        """
        Run the multi-turn investigation loop given an alert.

        Args:
            alert_context: Dictionary containing alert details (service, symptom, timestamp).

        Returns:
            Structured root cause report containing service, endpoint, function,
            cited evidence, and recommended actions.
        """
        # Step 1: Initialize conversation with system prompt and alert payload
        # Step 2: Query LLM for tool calls (metrics, traces, logs)
        # Step 3: Execute tool calls against Prometheus / Loki / Tempo
        # Step 4: Feed observation results back into message history
        # Step 5: Stop when final structured report is produced or max_steps reached
        raise NotImplementedError("Agent investigation loop will be implemented in Phase 6.")


if __name__ == "__main__":
    logger.info("agent_loop_skeleton_initialized")
