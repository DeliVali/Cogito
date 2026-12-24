"""The Responses dialect: `POST {base_url}/responses`, spoken by OpenAI and OpenRouter.

OpenAI's current models take tools only here. "Starting with GPT-5.4, Chat Completions does
not support tool calling with `reasoning_effort` values other than `none`", and GPT-6 Astra
and GPT-6.1 Sol refuse tools there at all (developers.openai.com/api/docs/guides/
migrate-to-responses and /latest-model, read 2026-12-24). OpenRouter serves every model it
has through the same shape, stateless (openrouter.ai/docs/api/reference/responses/overview,
read the same day), so one adapter covers both.

- **Nothing is kept by the service**: ``store: false`` and the whole conversation in each
  request. The model's reasoning comes back encrypted and goes out again unchanged with the
  calls it led to, as a signed `ThinkingBlock`; a reply after a tool call is worse without
  it. It is only sent to the model that wrote it.
- **What a model does not take is learned, not tabled.** A 400 that names a parameter the
  request can do without is sent once more without it, and the provider remembers
  (`_DROPPABLE`). Models differ in which of them they take, and the list changes monthly.
- **Prompt caching** is automatic, with a key that keeps one conversation on one machine.
  Claude through OpenRouter caches only when asked (``cache_control``).
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

import httpx

from cogito.cancel import CancelToken
from cogito.config.models import ModelEntry
from cogito.errors import ServiceError
from cogito.provider import ratelimit
from cogito.provider.base import (
    Capabilities,
    Chunk,
    Completed,
    Completion,
    ImageBlock,
    Message,
    RequestOptions,
    SamplingParams,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ThinkingDelta,
    ToolResultBlock,
    ToolSpec,
    Usage,
    image_data,
    missing_image,
    recent_result_images,
)
from cogito.provider.openai_api import (
    _ERROR_BODY_CHARS,
    _PROGRESS_INTERVAL,
    _RESULT_IMAGES_NOTE,
    _normalise_stop,
    _service_error,
    _stream_timing,
    _ToolCallAccumulator,
)

#: Added to a step's output limit: here the limit also counts the reasoning, which would
#: otherwise use up a file's worth of answer. OpenAI suggests 25,000 for both at first
#: ("Allocating space for reasoning", read 2026-12-24); a step's own limit is up to 16,384.
_REASONING_ROOM = 16_384

#: What a request can do without, as the service's 400 names it (`error.param`).
_DROPPABLE = (
    "reasoning.effort",
    "reasoning.summary",
    "reasoning",
    "include",
    "temperature",
    "top_p",
    "max_output_tokens",
    "parallel_tool_calls",
    "prompt_cache_key",
    "cache_control",
)

#: The composer's thinking level as an effort. "normal" sends none: the model's own default.
_EFFORTS = {"off": "none", "long": "high", "free": "xhigh"}
#: Tried in turn when a model refuses one.
_EFFORT_FALLBACK = {"none": "minimal", "minimal": "low", "xhigh": "high"}


class ResponsesProvider:
    """An endpoint that speaks `/responses`."""

    def __init__(
        self,
        entry: ModelEntry,
        api_key: str | None = None,
        *,
        timeout: float = 600.0,
        client: httpx.Client | None = None,
        options: RequestOptions | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._entry = entry
        self._api_key = api_key
        self._timeout = timeout
        self._client = client or httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0))
        self._options = options or RequestOptions()
        self._clock = clock
        self._shared = False
        #: What this model refused. The same object in every `configured` copy.
        self._refused: set[str] = set()
        self.name = entry.id

    @property
    def options(self) -> RequestOptions:
        return self._options

    def configured(self, options: RequestOptions) -> ResponsesProvider:
        """The same endpoint with other per-request options, sharing this connection."""
        if options == self._options:
            return self
        copy = ResponsesProvider(
            self._entry,
            self._api_key,
            timeout=self._timeout,
            client=self._client,
            options=options,
            clock=self._clock,
        )
        copy._shared = True
        copy._refused = self._refused
        return copy

    def capabilities(self) -> Capabilities:
        native = self._options.native_tools
        return Capabilities(
            native_tool_calls=(
                bool(self._entry.args.get("native_tools", True)) if native is None else native
            ),
            parallel_tool_calls=True,
            reasoning_channel=True,
            max_context=int(self._entry.args.get("ctx", 128_000)),  # type: ignore[call-overload]
            context_known="ctx" in self._entry.args,
            vision=self.sees_images(),
        )

    def sees_images(self) -> bool:
        return bool(self._entry.args.get("vision", False))

    # -- the request ---------------------------------------------------------------------

    def _payload(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec], params: SamplingParams
    ) -> dict[str, Any]:
        instructions, items = _encode(messages, self._entry.model)
        refused = self._refused
        payload: dict[str, Any] = {
            "model": self._entry.model,
            "input": items,
            "stream": True,
            "store": False,
            "include": ["reasoning.encrypted_content"],
            "max_output_tokens": self._output_limit(params.max_tokens),
            "prompt_cache_key": _conversation_key(messages),
        }
        if instructions:
            payload["instructions"] = instructions
        # Reasoning models refuse a sampler, so only one the entry sets by hand is sent.
        for name in ("temperature", "top_p"):
            if name in self._entry.sampling:
                payload[name] = getattr(params, name)
        reasoning: dict[str, Any] = {"summary": "auto"}
        effort = _EFFORTS.get(self._options.thinking_level or "")
        while effort is not None and f"effort {effort}" in refused:
            effort = _EFFORT_FALLBACK.get(effort)
        if effort is not None:
            reasoning["effort"] = effort
        payload["reasoning"] = reasoning
        if tools and self.capabilities().native_tool_calls:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": dict(tool.parameters),
                    "strict": False,
                }
                for tool in tools
            ]
            payload["tool_choice"] = "auto"
            payload["parallel_tool_calls"] = self._options.parallel_tool_calls is not False
        if _caches_when_asked(self._entry):
            payload["cache_control"] = {"type": "ephemeral"}
        for name in refused:
            outer, _, inner = name.partition(".")
            if inner and isinstance(payload.get(outer), dict):
                payload[outer].pop(inner, None)
            elif not inner:
                payload.pop(outer, None)
        if not payload.get("reasoning", True):
            del payload["reasoning"]
        return payload

    def _output_limit(self, wanted: int) -> int:
        limit = wanted + _REASONING_ROOM
        most = self._entry.args.get("max_output")
        if isinstance(most, int) and not isinstance(most, bool) and most > 0:
            limit = min(limit, most)
        return limit

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _learn(self, status: int, body: str, payload: Mapping[str, Any]) -> bool:
        """Remember what a 400 says this model does not take. True when the request is worth
        sending again without it."""
        if status != 400:
            return False
        try:
            error = json.loads(body).get("error") or {}
        except (ValueError, AttributeError):
            return False
        if not isinstance(error, Mapping):
            return False
        param = str(error.get("param") or "")
        said = f"{param} {error.get('message') or ''}".lower()
        effort = (payload.get("reasoning") or {}).get("effort")
        if effort and "effort" in said:
            self._refused.add(f"effort {effort}")
            return True
        for name in _DROPPABLE:
            outer, _, inner = name.partition(".")
            sent = payload.get(outer)
            held = isinstance(sent, Mapping) and inner in sent if inner else sent is not None
            wanted = param.split("[")[0]
            matches = wanted == name if param else (inner or outer).replace("_", " ") in said.replace("_", " ")
            if held and name not in self._refused and matches:
                self._refused.add(name)
                return True
        # "Encrypted content is not supported with this model." names no parameter.
        if "encrypted" in said and "include" not in self._refused:
            self._refused.add("include")
            return True
        return False

    # -- the reply -----------------------------------------------------------------------

    def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        *,
        params: SamplingParams,
        cancel: CancelToken,
    ) -> Iterator[Chunk]:
        url = f"{self._entry.base_url}/responses"
        reply = _Reply(self._entry.model)
        rate_limits: dict[str, Any] = {}
        first_at: float | None = None
        last_at: float | None = None
        progress_at = float("-inf")
        kwargs: dict[str, Any] = {"headers": self._headers()}
        if self._options.timeout is not None:
            kwargs["timeout"] = self._options.timeout
        try:
            for _attempt in range(len(_DROPPABLE)):
                payload = self._payload(messages, tools, params)
                with self._client.stream("POST", url, json=payload, **kwargs) as response:
                    if response.status_code >= 400:
                        text = response.read().decode("utf-8", "replace")
                        if self._learn(response.status_code, text, payload):
                            continue
                        raise _service_error(
                            self._entry.id,
                            f"HTTP {response.status_code} from {url}",
                            text,
                            url,
                            status=response.status_code,
                            retry_after=response.headers.get("retry-after"),
                        )
                    rate_limits = ratelimit.from_headers(response.headers)
                    for line in response.iter_lines():
                        if cancel.cancelled:
                            reply.finish = "cancelled"
                            break
                        if not line.startswith("data:"):
                            continue
                        try:
                            event = json.loads(line[5:])
                        except json.JSONDecodeError:
                            continue  # "[DONE]", which OpenRouter still ends with
                        if not isinstance(event, dict):
                            continue
                        last_at = self._clock()
                        if failure := _failure(event):
                            raise _service_error(
                                self._entry.id,
                                f"error in the stream from {url}",
                                json.dumps({"error": failure}),
                                url,
                                status=failure.get("status"),
                                retry_after=None,
                            )
                        chunk = reply.take(event)
                        if chunk is not None:
                            first_at = last_at if first_at is None else first_at
                            yield chunk
                        elif event.get("type") == "response.function_call_arguments.delta":
                            first_at = last_at if first_at is None else first_at
                            if last_at - progress_at >= _PROGRESS_INTERVAL:
                                progress_at = last_at
                                row = reply.calls.progress(int(event.get("output_index") or 0))
                                if row is not None:
                                    yield row
                        if reply.finish:
                            break
                break
        except httpx.HTTPError as exc:
            if not cancel.cancelled:
                raise ServiceError(
                    f"{self._entry.id}: {type(exc).__name__}: {exc}",
                    code=type(exc).__name__,
                    endpoint=url,
                    provider_message=str(exc)[:_ERROR_BODY_CHARS],
                ) from exc
            reply.finish = "cancelled"
        if not reply.finish:
            if not cancel.cancelled:
                # The connection closed with no `response.completed`: what came is cut off.
                raise ServiceError(
                    f"{self._entry.id}: the reply ended before it was complete",
                    code="incomplete_stream",
                    endpoint=url,
                    provider_message="the reply ended before it was complete",
                )
            reply.finish = "cancelled"
        text = "".join(reply.text)
        native = reply.calls.finish()
        yield Completed(
            Completion(
                message=Message(
                    role="assistant",
                    blocks=(*reply.reasoning, *((TextBlock(text),) if text else ())),
                ),
                usage=reply.usage,
                stop_reason=_normalise_stop(reply.finish, native),
                raw_text=text,
                native_tool_calls=native,
                model=self._entry.model,
                timing=_stream_timing(first_at, last_at, reply.usage),
                rate_limits=rate_limits or None,
                truncated=reply.finish == "length",
            )
        )

    def close(self) -> None:
        if not self._shared:
            self._client.close()


class _Reply:
    """What a reply's events add up to."""

    def __init__(self, model: str) -> None:
        self._model = model
        self.text: list[str] = []
        self.reasoning: list[ThinkingBlock] = []
        self.calls = _ToolCallAccumulator()
        self.usage = Usage()
        #: "stop", "length" or "cancelled"; empty while it goes on.
        self.finish = ""

    def take(self, event: Mapping[str, Any]) -> TextDelta | ThinkingDelta | None:
        kind = event.get("type")
        index = int(event.get("output_index") or 0)
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            piece = str(event.get("delta") or "")
            self.text.append(piece)
            return TextDelta(piece) if piece else None
        if kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            piece = str(event.get("delta") or "")
            return ThinkingDelta(piece) if piece else None
        if kind == "response.reasoning_summary_part.added" and event.get("summary_index"):
            return ThinkingDelta("\n\n")
        if kind == "response.function_call_arguments.delta":
            self.calls.feed([{"index": index, "function": {"arguments": event.get("delta")}}])
        elif kind == "response.output_item.added":
            item = event.get("item") or {}
            if item.get("type") == "function_call":
                self.calls.feed(
                    [{"index": index, "id": item.get("call_id"), "function": {"name": item.get("name")}}]
                )
        elif kind == "response.output_item.done":
            self._done(index, event.get("item") or {})
        elif kind in ("response.completed", "response.incomplete"):
            response = event.get("response") or {}
            self.usage = _usage(response.get("usage"))
            reason = (response.get("incomplete_details") or {}).get("reason")
            self.finish = "length" if reason == "max_output_tokens" else "stop"
        return None

    def _done(self, index: int, item: Mapping[str, Any]) -> None:
        if item.get("type") == "function_call":
            # The finished item is the record; the deltas were for the live row.
            self.calls.replace(index, item.get("call_id"), item.get("name"), item.get("arguments"))
        elif item.get("type") == "reasoning" and (
            item.get("encrypted_content") or item.get("content")  # DeepSeek's is plain text
        ):
            kept = {
                key: value
                for key, value in item.items()
                if key in ("type", "summary", "content", "encrypted_content", "signature", "format")
            }
            self.reasoning.append(
                ThinkingBlock(
                    "", signature=json.dumps({"responses": self._model, "item": kept}), redacted=True
                )
            )


def _failure(event: Mapping[str, Any]) -> dict[str, Any] | None:
    if event.get("type") == "response.failed":
        error = (event.get("response") or {}).get("error")
    elif event.get("type") == "error" or (event.get("error") and "type" not in event):
        error = event.get("error") or event
    else:
        return None
    error = dict(error) if isinstance(error, Mapping) else {"message": str(error or "failed")}
    code = error.get("code")
    status = event.get("status") or (code if isinstance(code, int) else None)
    if status is None:
        status = {"rate_limit_exceeded": 429, "server_error": 500}.get(str(code))
    return {**error, "status": status if isinstance(status, int) else None}


def _usage(raw: object) -> Usage:
    if not isinstance(raw, Mapping):
        return Usage()
    details = raw.get("input_tokens_details") or {}
    return Usage(
        input_tokens=int(raw.get("input_tokens") or 0),
        output_tokens=int(raw.get("output_tokens") or 0),
        cache_creation_input_tokens=int(details.get("cache_write_tokens") or 0),
        cache_read_input_tokens=int(details.get("cached_tokens") or 0),
    )


def is_responses_signature(signature: str) -> bool:
    """Whether a `ThinkingBlock`'s signature is this dialect's, which no other API takes."""
    return signature.startswith('{"responses":')


def _reasoning_item(block: ThinkingBlock, model: str) -> dict[str, Any] | None:
    if not is_responses_signature(block.signature):
        return None
    held = json.loads(block.signature)
    return held["item"] if held.get("responses") == model else None


def _image_part(image: ImageBlock) -> dict[str, Any]:
    data = image_data(image)
    if data is None:
        return {"type": "input_text", "text": missing_image(image)}
    return {"type": "input_image", "image_url": f"data:{image.media_type};base64,{data}"}


def _encode(messages: Sequence[Message], model: str) -> tuple[str, list[dict[str, Any]]]:
    """``instructions`` (the leading system message) and the ``input`` items."""
    instructions = ""
    items: list[dict[str, Any]] = []
    kept = recent_result_images(messages)
    for position, message in enumerate(messages):
        text = message.flat_text()
        if message.role == "system":
            if position == 0:
                instructions = text
            else:
                items.append({"role": "system", "content": text})
            continue
        results = [b for b in message.blocks if isinstance(b, ToolResultBlock)]
        if results:
            items.extend(
                {"type": "function_call_output", "call_id": r.tool_use_id, "output": r.content}
                for r in results
            )
            shown = [_image_part(i) for r in results for i in r.images if id(i) in kept]
            if shown:
                note = {"type": "input_text", "text": _RESULT_IMAGES_NOTE}
                items.append({"role": "user", "content": [note, *shown]})
            continue
        if message.role == "assistant":
            for block in message.blocks:
                if isinstance(block, ThinkingBlock) and (item := _reasoning_item(block, model)):
                    items.append(item)
            if text:
                items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    }
                )
            items.extend(
                {
                    "type": "function_call",
                    "call_id": use.id,
                    "name": use.name,
                    "arguments": json.dumps(dict(use.input), ensure_ascii=False),
                }
                for use in message.tool_uses
            )
            continue
        parts = [_image_part(image) for image in message.images]
        if parts:
            items.append({"role": "user", "content": [*parts, {"type": "input_text", "text": text}]})
        else:
            items.append({"role": "user", "content": text})
    return instructions, items


def _conversation_key(messages: Sequence[Message]) -> str:
    """The same for every request of a conversation: its first two messages."""
    opening = "\0".join(message.flat_text() for message in messages[:2])
    return hashlib.sha256(opening.encode("utf-8", "replace")).hexdigest()[:32]


def _caches_when_asked(entry: ModelEntry) -> bool:
    host = urlparse(entry.base_url).hostname or ""
    return host.endswith("openrouter.ai") and entry.model.lstrip("~").startswith("anthropic/")

