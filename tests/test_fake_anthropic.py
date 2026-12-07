"""Tests for the shared fake Anthropic client's request validation."""

from typing import Any

import pytest

from tests.fake_anthropic import FakeAPIRejection, FakeClient, FakeResponse

_BASE: dict[str, Any] = {
    "model": "claude-sonnet-5-5",
    "max_tokens": 1024,
    "messages": [{"role": "user", "content": "hi"}],
}


def _stream(**overrides: Any) -> FakeClient:
    client = FakeClient(response=FakeResponse("end_turn", []))
    client.messages.stream(**{**_BASE, **overrides})
    return client


class TestRejectedParameters:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"tool_choice": {"type": "tool", "name": "submit_sessions"}},
            {"tool_choice": {"type": "any"}},
            {"thinking": {"type": "disabled"}},
            {"thinking": {"type": "enabled", "budget_tokens": 2048}},
            {"temperature": 0.2},
            {"top_p": 0.9},
            {"top_k": 5},
            {
                "messages": [
                    {"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "Sure,"},
                ]
            },
        ],
    )
    def test_rejected(self, overrides: dict) -> None:
        with pytest.raises(FakeAPIRejection):
            _stream(**overrides)

    def test_rejected_request_is_not_recorded(self) -> None:
        client = FakeClient(response=FakeResponse("end_turn", []))
        with pytest.raises(FakeAPIRejection):
            client.messages.stream(**_BASE, tool_choice={"type": "any"})
        assert client.messages.stream_calls == []


class TestAcceptedRequest:
    def test_accepted_request_passes_and_is_recorded(self) -> None:
        client = _stream(
            tool_choice={"type": "auto"},
            thinking={"type": "adaptive"},
            tools=[{"name": "t", "input_schema": {"type": "object"}}],
        )
        assert len(client.messages.stream_calls) == 1
        assert client.messages.stream_calls[0]["tool_choice"] == {"type": "auto"}
