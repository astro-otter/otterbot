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


class InvalidOutput(RuntimeError):
    """The model's reply did not validate against the schema, even after a retry"""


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
        self,
        system: str,
        user: str,
        schema: dict,
        max_tokens: int = 32000,
        strict: bool = True,
    ) -> dict:
        """
        strict: constrain decoding to the schema (structured outputs). Large
        schemas compile to a grammar the API refuses, so with strict=False the
        schema goes in the prompt instead, the reply is validated here, and the
        model gets one chance to correct a reply that does not validate.
        """
        messages = [{"role": "user", "content": user}]
        if strict:
            fmt = {"type": "json_schema", "schema": schema}
            return json.loads(self._call(system, messages, max_tokens, fmt))

        system = (
            f"{system}\n\nReturn only one JSON object, with no other text, that "
            f"validates against this JSON schema:\n{json.dumps(schema)}"
        )
        errors = []
        for _ in range(2):
            text = self._call(system, messages, max_tokens)
            try:
                value = parse_json(text)
                errors = schema_errors(value, schema)
            except ValueError as e:
                errors = [f"not valid JSON: {e}"]
            if not errors:
                return value
            # thinking blocks are left out of the replayed turn on purpose
            messages += [
                {"role": "assistant", "content": [{"type": "text", "text": text}]},
                {
                    "role": "user",
                    "content": "That reply does not validate against the schema:\n"
                    + "\n".join(f"- {e}" for e in errors)
                    + "\nReturn the corrected JSON object only.",
                },
            ]
        raise InvalidOutput("; ".join(errors))

    def _call(self, system, messages, max_tokens, fmt=None) -> str:
        if self.usage.total >= self.max_run_tokens:
            raise BudgetExceeded(
                f"run token budget of {self.max_run_tokens} used ({self.usage.total})"
            )
        output_config = {"effort": self.effort}
        if fmt is not None:
            output_config["format"] = fmt
        # Long inputs (whole papers) and thinking can take a while, so stream and
        # collect the final message. A policy refusal is retried on the fallback
        # model the API picks for that refusal category.
        with self.client.beta.messages.stream(
            model=self.model,
            max_tokens=max_tokens,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config=output_config,
            system=system,
            messages=messages,
        ) as stream:
            message = stream.get_final_message()

        self.usage.calls += 1
        self.usage.input_tokens += message.usage.input_tokens
        self.usage.output_tokens += message.usage.output_tokens
        if message.stop_reason == "refusal":
            raise ModelRefused(str(getattr(message, "stop_details", "")))
        if message.stop_reason == "max_tokens":
            raise RuntimeError("model output hit max_tokens before finishing the JSON")
        return "".join(b.text for b in message.content if b.type == "text")


def parse_json(text: str):
    """The JSON object in a reply, allowing for a ```json fence around it"""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the reply")
    return json.loads(text[start : end + 1])


def schema_errors(value, schema: dict, limit: int = 20) -> list[str]:
    from jsonschema import Draft202012Validator

    out = []
    for e in Draft202012Validator(schema).iter_errors(value):
        where = "/".join(str(p) for p in e.absolute_path) or "(top level)"
        out.append(f"{where}: {e.message}")
        if len(out) >= limit:
            break
    return out
