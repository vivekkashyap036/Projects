"""A small manual tool-use loop on the Claude Messages API, shared by both agents.

A manual loop (rather than the SDK's tool runner) is used on purpose: every tool
call is recorded to a transcript for audit, and tools that *propose* decisions
write to the approval log instead of to SAP, so people approve decisions until
the agents earn trust.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

MODEL = os.environ.get("FONTERRA_AGENTS_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("FONTERRA_AGENTS_EFFORT", "high")
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AgentError(RuntimeError):
    pass


class ToolInputError(ValueError):
    """Raised by a tool when its input is wrong; reported back to Claude as an error result."""


@dataclass
class Tool:
    name: str
    description: str
    properties: dict[str, Any]
    fn: Callable[..., Any]
    required: list[str] | None = None

    def definition(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": self.properties,
                "required": self.required if self.required is not None else list(self.properties),
                "additionalProperties": False,
            },
        }


class ToolRegistry:
    def __init__(self) -> None:
        self.tools: dict[str, Tool] = {}

    def add(self, name: str, description: str, properties: dict[str, Any] | None = None):
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.tools[name] = Tool(name, description, properties or {}, fn)
            return fn
        return deco

    def definitions(self) -> list[dict[str, Any]]:
        return [t.definition() for t in self.tools.values()]

    def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        tool = self.tools.get(name)
        if tool is None:
            return f"Unknown tool {name}", True
        missing = [k for k in (tool.required or tool.properties) if k not in args]
        if missing:
            return f"Missing required input(s): {', '.join(missing)}", True
        try:
            result = tool.fn(**args)
        except (ToolInputError, KeyError, ValueError) as exc:
            return f"Error: {exc}", True
        return (result if isinstance(result, str) else json.dumps(result, default=str, indent=1)), False


@dataclass
class AgentResult:
    text: str
    transcript: list[dict[str, Any]] = field(default_factory=list)
    turns: int = 0
    usage: dict[str, int] = field(default_factory=dict)


def _block_get(block: Any, key: str, default: Any = None) -> Any:
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def run_agent(
    *,
    system: str,
    task: str,
    tools: ToolRegistry,
    client: Any = None,
    model: str = MODEL,
    effort: str = EFFORT,
    max_turns: int = 60,
    transcript_path: Path | None = None,
) -> AgentResult:
    if client is None:
        import anthropic

        client = anthropic.Anthropic()

    messages: list[dict[str, Any]] = [{"role": "user", "content": task}]
    result = AgentResult(text="")
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0}

    for turn in range(1, max_turns + 1):
        response = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=system,
            tools=tools.definitions(),
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            cache_control={"type": "ephemeral"},  # tools + system + history are reused every turn
            betas=[FALLBACK_BETA],
            fallbacks="default",  # on a policy decline, re-run on a fallback model in the same call
        )
        result.turns = turn
        u = getattr(response, "usage", None)
        for k in usage:
            usage[k] += getattr(u, k, 0) or 0

        stop = response.stop_reason
        if stop == "refusal":
            details = getattr(response, "stop_details", None)
            raise AgentError(f"Claude declined the request: {details}")
        messages.append({"role": "assistant", "content": response.content})

        if stop == "pause_turn":
            continue
        if stop == "max_tokens":
            raise AgentError("Response hit max_tokens before finishing; rerun with a narrower task.")

        tool_uses = [b for b in response.content if _block_get(b, "type") == "tool_use"]
        if stop != "tool_use" or not tool_uses:
            result.text = "\n".join(
                _block_get(b, "text", "") for b in response.content if _block_get(b, "type") == "text"
            ).strip()
            break

        tool_results = []
        for block in tool_uses:
            name, args = _block_get(block, "name"), _block_get(block, "input") or {}
            output, is_error = tools.call(name, args)
            result.transcript.append({"turn": turn, "tool": name, "input": args, "output": output, "is_error": is_error})
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": _block_get(block, "id"),
                "content": output,
                **({"is_error": True} if is_error else {}),
            })
        messages.append({"role": "user", "content": tool_results})  # all results in one message
    else:
        raise AgentError(f"Agent did not finish within {max_turns} turns")

    result.usage = usage
    if transcript_path:
        transcript_path.write_text(json.dumps(
            {"model": model, "turns": result.turns, "usage": usage, "tool_calls": result.transcript, "final": result.text},
            indent=1, default=str,
        ))
    return result
