"""The Responses dialect: `POST {base_url}/responses`, spoken by OpenAI, OpenRouter, xAI and
DeepSeek.

OpenAI's current models take tools only here. "Starting with GPT-5.4, Chat Completions does
not support tool calling with `reasoning_effort` values other than `none`", and GPT-6 Astra
and GPT-6.1 Sol refuse tools there at all (developers.openai.com/api/docs/guides/
migrate-to-responses and /latest-model, read 2026-12-24). OpenRouter serves every model it
has through the same shape, stateless (openrouter.ai/docs/api/reference/responses/overview,
read the same day); xAI recommends it and DeepSeek offers it. One adapter covers the four.

- **Nothing is kept by the service**: ``store: false`` and the whole conversation in each
  request. The model's reasoning comes back encrypted and goes out again unchanged with the
  calls it led to, as a signed `ThinkingBlock`; a reply after a tool call is worse without
  it. It is only sent to the model that wrote it. DeepSeek's is plain text.
- **A reply goes back as it came**: its items in their order, each message with its
  ``phase``. From GPT-6.2 on OpenAI drops the reasoning that follows anything changed
  (developers.openai.com/api/docs/guides/keep-prefix-unchanged and /conversation-state).
- **The system prompt goes first in ``input``** for OpenAI's models, as a developer message:
  from GPT-6.2 on ``instructions`` are placed after ``input`` and never cached
  (/guides/prompt-caching, all read 2026-12-24).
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
from cogito.provider import effort, ratelimit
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

#: What OpenRouter calls an error inside a stream (openrouter.ai/docs/api_reference/
#: errors-and-debugging, read 2026-12-24), as the status it stands for.
_ERROR_TYPES = {
    "authentication": 401, "payment_required": 402, "context_length_exceeded": 400,
    "not_found": 404, "rate_limit_exceeded": 429, "provider_unavailable": 502,
    "provider_overloaded": 503, "server_error": 500, "server_is_overloaded": 503,
}
#: xAI's own unit: one US dollar is 10,000,000,000 ticks (docs.grok.com/developers/
#: cost-tracking, read 2026-12-24).
TICKS = 10_000_000_000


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
            append_only=_openai_model(self._entry),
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
        if instructions and _openai_model(self._entry):
            items.insert(0, {"role": "developer", "content": instructions})
        elif instructions:
            payload["instructions"] = instructions
        # Reasoning models refuse a sampler, so only one the entry sets by hand is sent.
        for name in ("temperature", "top_p"):
            if name in self._entry.sampling:
                payload[name] = getattr(params, name)
        reasoning: dict[str, Any] = {"summary": "auto"}
        if level := effort.effort(
            self._entry,
            self._options.thinking_level,
            [name.removeprefix("effort ") for name in refused if name.startswith("effort ")],
        ):
            reasoning["effort"] = level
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
        if status not in (400, 422):
            return False
        try:
            error = json.loads(body).get("error") or {}
        except (ValueError, AttributeError):
            return False
        if isinstance(error, str):  # xAI's is only the sentence
            error = {"message": error}
        if not isinstance(error, Mapping):
            return False
        param = str(error.get("param") or "")
        said = f"{param} {error.get('message') or ''}".lower()
        if "api key" in said:
            return False
        sent_effort = (payload.get("reasoning") or {}).get("effort")
        if sent_effort and "effort" in said:
            self._refused.add(f"effort {sent_effort}")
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
            for _attempt in range(len(_DROPPABLE) + len(effort.LEVELS)):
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
                            retry_after=_wait(response.headers),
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
        #: How much of the reply came before the item now arriving: characters and calls.
        self._at = [0, 0]
        self._calls_seen = 0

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
            if item.get("type") in ("message", "reasoning"):
                self._at = [sum(map(len, self.text)), self._calls_seen]
            if item.get("type") == "function_call":
                self._calls_seen += 1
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
            self._keep(kept)
        elif item.get("type") == "message" and item.get("phase"):
            # Its text is the reply's own; only where it began and its phase are kept.
            self._keep({"type": "message", "phase": item["phase"]})

    def _keep(self, item: Mapping[str, Any]) -> None:
        held = {"responses": self._model, "item": item, "at": self._at}
        self.reasoning.append(ThinkingBlock("", signature=json.dumps(held), redacted=True))


def _failure(event: Mapping[str, Any]) -> dict[str, Any] | None:
    kind = None
    if event.get("type") == "response.failed":
        response = event.get("response") or {}
        error, kind = response.get("error"), response.get("error_type")
    elif event.get("type") == "error" or (event.get("error") and "type" not in event):
        error = event.get("error") or event
    else:
        return None
    error = dict(error) if isinstance(error, Mapping) else {"message": str(error or "failed")}
    if kind := kind or error.get("error_type"):  # finer than its code
        error["code"] = str(kind)
    code = error.get("code")
    status = event.get("status") or (code if isinstance(code, int) else None)
    if not isinstance(status, int):
        status = _ERROR_TYPES.get(str(code))
    return {**error, "status": status}


def _wait(headers: Mapping[str, str]) -> str | None:
    """How long the service asks to wait, in seconds; OpenAI may say it in milliseconds."""
    if said := headers.get("retry-after"):
        return said
    try:
        return str(float(headers["retry-after-ms"]) / 1000)
    except (KeyError, ValueError):
        return None


def _usage(raw: object) -> Usage:
    if not isinstance(raw, Mapping):
        return Usage()
    details = raw.get("input_tokens_details") or {}
    return Usage(
        input_tokens=int(raw.get("input_tokens") or 0),
        output_tokens=int(raw.get("output_tokens") or 0),
        cache_creation_input_tokens=int(details.get("cache_write_tokens") or 0),
        cache_read_input_tokens=int(details.get("cached_tokens") or 0),
        cost=_charged(raw),
    )


def _charged(usage: Mapping[str, Any]) -> float | None:
    """What the service says it charged, in US dollars: OpenRouter's ``cost`` (a credit is a
    dollar) or xAI's ``cost_in_usd_ticks``. None from one that does not say."""
    said, ticks = usage.get("cost"), usage.get("cost_in_usd_ticks")
    if isinstance(said, int | float) and not isinstance(said, bool):
        return float(said)
    if isinstance(ticks, int) and not isinstance(ticks, bool):
        return ticks / TICKS
    return None


def is_responses_signature(signature: str) -> bool:
    """Whether a `ThinkingBlock`'s signature is this dialect's, which no other API takes."""
    return signature.startswith('{"responses":')


def _kept_items(message: Message, model: str) -> Iterator[tuple[dict[str, Any], list[int]]]:
    """What this model's own reply had besides its text and calls, each with where it stood:
    the characters and calls before it (`_Reply`)."""
    for block in message.blocks:
        if isinstance(block, ThinkingBlock) and is_responses_signature(block.signature):
            held = json.loads(block.signature)
            if held.get("responses") == model:
                yield held["item"], held.get("at") or [0, 0]


def _reply_items(message: Message, model: str) -> list[dict[str, Any]]:
    """An assistant message as the items it came in, in their order."""
    text, calls = message.flat_text(), message.tool_uses
    items: list[dict[str, Any]] = []
    said = called = 0
    phase = None

    def catch_up(chars: int | None, uses: int | None) -> None:
        nonlocal said, called
        if piece := text[said:chars]:
            part = {"type": "output_text", "text": piece}
            items.append({"type": "message", "role": "assistant", "content": [part],
                          **({"phase": phase} if phase else {})})
            said += len(piece)
        for use in calls[called:uses]:
            items.append({
                "type": "function_call", "call_id": use.id, "name": use.name,
                "arguments": json.dumps(dict(use.input), ensure_ascii=False),
            })
            called += 1

    for item, (chars, uses) in _kept_items(message, model):
        catch_up(chars, uses)
        if item.get("type") == "message":
            phase = item.get("phase")
        else:
            items.append(item)
    catch_up(None, None)
    return items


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
            items.extend(_reply_items(message, model))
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


def _openai_model(entry: ModelEntry) -> bool:
    """One of OpenAI's, from OpenAI or through OpenRouter."""
    host = urlparse(entry.base_url).hostname or ""
    return host.endswith("openai.com") or (
        host.endswith("openrouter.ai") and entry.model.lstrip("~").startswith("openai/")
    )


def _caches_when_asked(entry: ModelEntry) -> bool:
    host = urlparse(entry.base_url).hostname or ""
    return host.endswith("openrouter.ai") and entry.model.lstrip("~").startswith("anthropic/")

