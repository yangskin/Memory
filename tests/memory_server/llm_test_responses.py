"""Shared response fixtures for the Memory client LLM tests."""
from __future__ import annotations

import json
from typing import Any

from servers.memory_server.memory_llm import LLMClient, LLMConfig


def chat_completion_body(text: str, prompt_tokens: int, completion_tokens: int) -> str:
    return json.dumps(
        {
            "choices": [{"message": {"role": "assistant", "content": text}}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
    )


def scripted_transport(replies: list[str]):
    bodies = list(replies)

    def _xport(_url, _headers, _body, _timeout):  # noqa: ARG001
        if not bodies:
            raise AssertionError("ran out of canned responses")
        return 200, bodies.pop(0)

    return _xport


def stub_json_client_factory(payload: dict[str, Any]):
    def transport(url, headers, body, timeout):
        return 200, chat_completion_body(json.dumps(payload, ensure_ascii=False), 30, 20)

    def factory(plugin_root=None):
        return (
            LLMClient(
                LLMConfig(
                    api_key="sk-stub",
                    base_url="https://api.test",
                    model="m-stub",
                    max_input_tokens_per_call=32000,
                ),
                transport=transport,
            ),
            None,
        )

    return factory
