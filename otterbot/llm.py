"""
Calls to Claude that return JSON constrained to a schema.

The client is injectable so tests (and the evaluation harness) can substitute a
fake. Token usage is accumulated per run so a run can stop at a budget.
"""

from __future__ import annotations

import json
from dataclasses import dataclass


class BudgetExceeded(RuntimeError):
    pass


class ModelRefused(RuntimeError):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class JSONModel:
    """ask(system, user, schema) -> dict, using Claude structured outputs"""

    def __init__(
        self,
        model: str,
        effort: str,
        max_run_tokens: int,
        client=None,
        workspace_id: str | None = None,
    ):
        if client is None:
            import anthropic

            # an API key not scoped to a workspace must name one on every request
            headers = {"anthropic-workspace-id": workspace_id} if workspace_id else None
            client = anthropic.Anthropic(default_headers=headers)
        self.client = client
        self.model = model
        self.effort = effort
        self.max_run_tokens = max_run_tokens
        self.usage = Usage()

    def ask(
        self, system: str, user: str, schema: dict, max_tokens: int = 32000
    ) -> dict:
        if self.usage.total >= self.max_run_tokens:
            raise BudgetExceeded(
                f"run token budget of {self.max_run_tokens} used ({self.usage.total})"
            )
        # Long inputs (whole papers) and thinking can take a while, so stream and
        # collect the final message. A policy refusal is retried on the fallback
        # model the API picks for that refusal category.
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            system=system,
            messages=[{"role": "user", "content": user}],
        ) as stream:
            message = stream.get_final_message()

        self.usage.calls += 1
        self.usage.input_tokens += message.usage.input_tokens
        self.usage.output_tokens += message.usage.output_tokens
        if message.stop_reason == "refusal":
            raise ModelRefused(str(getattr(message, "stop_details", "")))
        if message.stop_reason == "max_tokens":
            raise RuntimeError("model output hit max_tokens before finishing the JSON")
        text = next(b.text for b in message.content if b.type == "text")
        return json.loads(text)
