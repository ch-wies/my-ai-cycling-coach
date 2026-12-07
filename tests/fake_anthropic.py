"""Shared fake Anthropic client for the AI tests.

The fake rejects request parameters that the real API rejects for the app's
model (`AI_MODEL`, Claude Sonnet 5.5), so a request the API would answer with
a 400 also fails in the mocked tests. The rejected parameters mirror the
constraints recorded in story 0014 (migration to Sonnet 5.5). Story 0019 added
this guard after a forced `tool_choice` passed the per-file fakes but would
have failed against the real API.
"""

import copy
from typing import Any

_FORCED_TOOL_CHOICES = {"any", "tool"}
_REJECTED_THINKING_TYPES = {"disabled", "enabled"}
_SAMPLING_PARAMS = ("temperature", "top_p", "top_k")


class FakeAPIRejection(Exception):
    pass


def check_request(kwargs: dict[str, Any]) -> None:
    tool_choice = kwargs.get("tool_choice")
    if (
        isinstance(tool_choice, dict)
        and tool_choice.get("type") in _FORCED_TOOL_CHOICES
    ):
        raise FakeAPIRejection(
            f"forced tool_choice {tool_choice!r} is not supported for this model"
        )

    thinking = kwargs.get("thinking")
    if isinstance(thinking, dict) and (
        thinking.get("type") in _REJECTED_THINKING_TYPES or "budget_tokens" in thinking
    ):
        raise FakeAPIRejection(f"thinking {thinking!r} is not supported for this model")

    for param in _SAMPLING_PARAMS:
        if param in kwargs:
            raise FakeAPIRejection(f"sampling parameter {param!r} is not supported")

    messages = kwargs.get("messages") or []
    if messages and messages[-1].get("role") == "assistant":
        raise FakeAPIRejection("assistant message prefill is not supported")


class FakeUsage:
    def __init__(self, input_tokens: int = 100, output_tokens: int = 50) -> None:
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class FakeResponse:
    def __init__(
        self, stop_reason: str, content: list, usage: FakeUsage | None = None
    ) -> None:
        self.stop_reason = stop_reason
        self.content = content
        self.usage = usage or FakeUsage()


class FakeStream:
    def __init__(self, response: FakeResponse) -> None:
        self._response = response

    def __enter__(self) -> "FakeStream":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def get_final_message(self) -> FakeResponse:
        return self._response


class FakeMessages:
    def __init__(
        self,
        response: FakeResponse | None = None,
        responses: list[FakeResponse] | None = None,
    ) -> None:
        self._response = response
        self._responses = list(responses) if responses is not None else None
        self.stream_calls: list[dict] = []

    def stream(self, **kwargs: Any) -> FakeStream:
        check_request(kwargs)
        # Deep-copy so later in-place mutation of `messages` (moving the cache
        # breakpoint forward) doesn't retroactively change what earlier calls
        # appear to have been made with.
        self.stream_calls.append(copy.deepcopy(kwargs))
        resp = self._responses.pop(0) if self._responses is not None else self._response
        assert resp is not None
        return FakeStream(resp)


class FakeClient:
    def __init__(
        self,
        response: FakeResponse | None = None,
        responses: list[FakeResponse] | None = None,
    ) -> None:
        self.messages = FakeMessages(response=response, responses=responses)
