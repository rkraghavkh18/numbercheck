"""A stand-in for the Claude API. The real SDK talks to it over a fake connection, so the tests
see exactly what would leave the computer, and nothing does."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2

from numbercheck.recipe import Recipe

Reply = Callable[[dict[str, Any]], Any]


def asked(body: dict[str, Any]) -> list[str]:
    """The ids a request asks for."""
    last: str = body["messages"][0]["content"][-1]["text"].rsplit("markers: ", 1)[1]
    return last.split(", ")


def is_second(body: dict[str, Any]) -> bool:
    return "whether a calculation says the same thing" in body["system"][0]["text"]


def message(
    text: str, stop: str = "end_turn", output: int = 100, model: str = "claude-opus-5-6",
    iterations: list[dict[str, Any]] | None = None, input: int = 1000,
) -> bytes:  # fmt: skip
    """An answer as a stream of events."""
    usage = {
        "input_tokens": input, "output_tokens": 1, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }  # fmt: skip
    start: dict[str, Any] = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": usage,
    }  # fmt: skip
    events: list[dict[str, Any]] = [{"type": "message_start", "message": start}]
    if text:
        events.append(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            }
        )
        for i in range(0, len(text), 400):
            piece = {"type": "text_delta", "text": text[i : i + 400]}
            events.append({"type": "content_block_delta", "index": 0, "delta": piece})
        events.append({"type": "content_block_stop", "index": 0})
    final = {**usage, "output_tokens": output, "iterations": iterations}
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": final,
        }
    )
    events.append({"type": "message_stop"})
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class FakeClaude:
    def __init__(self, reply: Reply) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self._reply = reply

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        self.headers.append(dict(request.headers))
        reply = self._reply(body)
        if isinstance(reply, httpx2.Response):
            return reply
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=reply)

    def client(self) -> anthropic.Anthropic:
        return anthropic.Anthropic(
            api_key="test-key-not-real",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self)),
        )

    def sent(self) -> str:
        return json.dumps(self.bodies, ensure_ascii=False)


def answering(recipes: list[Recipe], opinion: str = "same") -> Reply:
    """Answers with the given recipes, and with one opinion about each of them."""
    by_id = {r.id: r.model_dump(mode="json") for r in recipes}

    def reply(body: dict[str, Any]) -> bytes:
        ids = asked(body)
        if is_second(body):
            opinions = [{"id": i, "answer": opinion, "reason": ""} for i in ids]
            return message(json.dumps({"opinions": opinions}))
        return message(json.dumps({"recipes": [by_id[i] for i in ids if i in by_id]}))

    return reply


MARKER = re.compile(r"\[\[(n\d+)(?:: \w+)?\]\]")
