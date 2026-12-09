"""Cache-aware, cross-model streaming LLM client for PLE.

Supports all Google-sponsored models (`google-cloud/gemini-4-neon`,
`google-cloud/claude-opus-5-5`, `google-cloud/gemini-4-hydrogen`, etc.) and
local OpenAI-compatible servers (Ollama, vLLM, llama.cpp):
- Streams every call to keep connections alive well inside the 30-min egress
  proxy idle limit.
- Preserves Gemini `extra_content` / thought signatures and Claude signed
  `thinking_blocks`.
- Applies Claude ephemeral `cache_control` breakpoints while maintaining strict
  prefix immutability for 95% prompt-cache discounts on Neon and Opus 5.5.
- Supports per-call reasoning effort tiering (`low`, `medium`, `high`) with
  automatic graceful fallback if an endpoint rejects `reasoning_effort`.
- Sanitizes non-UTF-8 strings and unpaired surrogates before JSON serialization.
- Implements surgical tool-result clearing (never lossy full-transcript
  compaction) to preserve exact engineering tolerances and code citations.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import re
from typing import Any

import openai
import taskbridge

MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
RETRY_WAITS = (5, 15, 30, 60, 120)
MIN_OUTPUT = 1024
UNREAD_KEEP = 800

CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)|extra (inputs|fields)|unexpected",
    re.I,
)
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

# Approximate list prices per 1M tokens (input, output, cached_input) for local
# budget tracking & Stage 1 Pareto plots.
MODEL_PRICING: dict[str, tuple[float, float, float]] = {
    "gemini-4-neon": (3.00, 15.00, 0.15),
    "gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "gemini-4-carbon": (4.00, 20.00, 0.20),
    "gemini-4-argon": (4.00, 20.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "glm-5.2": (1.00, 4.00, 0.20),
    "gemma-4-26b": (0.20, 0.60, 0.05),
    "gpt-oss-120b": (0.15, 0.60, 0.04),
}


def sanitize_utf8(text: str) -> str:
  """Strips unpaired UTF-16 surrogates and NUL bytes so JSON never HTTP-400s."""
  if not isinstance(text, str):
    text = str(text)
  return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def visible(text: str) -> str:
  """Strips inline `<think>...</think>` reasoning tags from visible text."""
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def clip(text: str, limit: int = 24_000) -> str:
  """Middle-truncates oversized tool outputs while preserving head & tail."""
  text = sanitize_utf8(text)
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} chars clipped ...]\n"
      f"{text[-(limit - head):]}"
  )


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Validates tool-call JSON arguments and normalizes `call['arguments']`."""

  def _reject(const: str) -> None:
    raise ValueError(f"{const} is not valid JSON")

  try:
    args = json.loads(call["arguments"] or "{}", parse_constant=_reject)
    if not isinstance(args, dict):
      raise ValueError("arguments must be a JSON object")
    call["arguments"] = sanitize_utf8(json.dumps(args, ensure_ascii=False))
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return f"error: invalid JSON tool arguments ({exc}); retry with valid JSON object"


def _extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def _thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def _merged(old: Any, new: Any, key: str = "") -> Any:
  if key == "thinking_blocks" and isinstance(new, list):
    return _thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: _merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def _signed(block: Any) -> bool:
  return isinstance(block, dict) and bool(block.get("signature") or block.get("data"))


def _drop_unsigned_thinking(message: dict[str, Any]) -> dict[str, Any]:
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [b for b in message["thinking_blocks"] if _signed(b)]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(fields.get("thinking_blocks"), list):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if _signed(b)],
    }
  return message


class StreamReply:
  """Accumulates a streamed completion and preserves provider thought fields."""

  def __init__(self) -> None:
    self.text = ""
    self.reasoning = ""
    self.calls: dict[int, dict[str, Any]] = {}
    self.usage: Any = None
    self.finish: str | None = None
    self.extra: dict[str, Any] = {}
    self._by_index: dict[int, int] = {}
    self._by_id: dict[str, int] = {}
    self._last: int | None = None

  def add_call(self, part: Any) -> None:
    index = getattr(part, "index", None)
    call_id = getattr(part, "id", None) or ""
    fn = getattr(part, "function", None)
    name = (getattr(fn, "name", None) or "") if fn else ""

    key = self._by_index.get(index) if index is not None else None
    if key is not None and call_id and self.calls[key]["id"] not in ("", call_id):
      key = None
    if key is not None and not call_id and name and self._is_new_call(self.calls[key], name):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._is_new_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key

    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (getattr(fn, "arguments", None) or "") if fn else ""
    call["extra"] = _merged(call["extra"], _extra_fields(part, CALL_FIELDS))
    if fn:
      call["function_extra"] = _merged(
          call["function_extra"], _extra_fields(fn, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _is_new_call(call: dict[str, Any], name: str) -> bool:
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def to_message(self) -> dict[str, Any]:
    raw = getattr(self, "_raw_message", None)
    if isinstance(raw, dict):
      out = dict(raw)
      if self.calls and "tool_calls" in out:
        # Reflect any normalized JSON arguments written by parse_arguments()
        for tc_out, c in zip(out["tool_calls"], self.calls.values()):
          if isinstance(tc_out, dict) and isinstance(tc_out.get("function"), dict):
            tc_out["function"]["arguments"] = c["arguments"]
      return out
    msg: dict[str, Any] = {
        **self.extra,
        "role": "assistant",
        "content": sanitize_utf8(self.text) if self.text else None,
    }
    if self.calls:
      msg["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"] or f"call_{i}",
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for i, c in enumerate(self.calls.values())
      ]
    if self.reasoning:
      msg["reasoning_content"] = sanitize_utf8(self.reasoning)
    return _drop_unsigned_thinking(msg)


@dataclasses.dataclass
class UsageTracker:
  """Tracks total tokens, cache-read ratio, and estimated USD spend per task."""

  model: str
  input_tokens: int = 0
  output_tokens: int = 0
  cache_read_tokens: int = 0
  calls: int = 0

  def record(self, inp: int, out: int, cached: int) -> None:
    self.input_tokens += max(0, int(inp))
    self.output_tokens += max(0, int(out))
    self.cache_read_tokens += max(0, int(cached))
    self.calls += 1

  @property
  def cache_ratio(self) -> float:
    return (self.cache_read_tokens / self.input_tokens) if self.input_tokens > 0 else 0.0

  @property
  def estimated_usd(self) -> float:
    key = next((k for k in MODEL_PRICING if k in self.model.lower()), None)
    if key is None:
      return 0.0
    in_p, out_p, cache_p = MODEL_PRICING[key]
    uncached = max(0, self.input_tokens - self.cache_read_tokens)
    return (
        uncached * in_p + self.cache_read_tokens * cache_p + self.output_tokens * out_p
    ) / 1_000_000.0

  def summary(self) -> str:
    return (
        f"calls={self.calls} in={self.input_tokens:,} out={self.output_tokens:,} "
        f"cached={self.cache_read_tokens:,} ({self.cache_ratio:.1%}) "
        f"est_usd=${self.estimated_usd:.2f}"
    )


class StreamBadRequest(openai.OpenAIError):
  """In-stream 400-equivalent error."""


class StreamCut(openai.OpenAIError):
  """Dropped or unfinished SSE stream."""


class OutOfTime(Exception):
  """Task time budget exhausted."""


def prune_old_images(
    messages: list[dict[str, Any]],
    keep_recent_images: int = 3,
) -> int:
  """Replaces older base64 `image_url` blocks in user turns with compact text notes.

  Preserves all accompanying RapidOCR/text summary blocks and keeps the most
  recent `keep_recent_images` PNGs intact so long multi-sheet drawing packages
  never hit HTTP 400 payload-size limits or bloat context tokens.
  """
  img_locs: list[tuple[int, int]] = []
  for mi, m in enumerate(messages):
    content = m.get("content")
    if isinstance(content, list):
      for pi, part in enumerate(content):
        if isinstance(part, dict) and part.get("type") == "image_url":
          img_locs.append((mi, pi))
  if len(img_locs) <= keep_recent_images:
    return 0
  to_prune = img_locs[:-keep_recent_images] if keep_recent_images > 0 else img_locs
  for mi, pi in to_prune:
    messages[mi]["content"][pi] = {
        "type": "text",
        "text": "[older blueprint image pruned to save context/payload budget; OCR text summary above retained — re-call inspect_drawing(mode='crop') if you need to re-view it]",
    }
  return len(to_prune)


def surgical_clear_tool_results(
    messages: list[dict[str, Any]],
    keep_recent_tools: int = 6,
    min_chars: int = 1800,
) -> int:
  """Replaces bulky older tool payloads with compact file/tool placeholders.

  Preserves strict prefix immutability for message[0..1] and never deletes
  `tool_call` records or recent turns. Avoids lossy full-transcript compaction.
  """
  tool_indices = [
      i for i, m in enumerate(messages)
      if m.get("role") == "tool" and isinstance(m.get("content"), str)
  ]
  if len(tool_indices) <= keep_recent_tools:
    return 0
  candidates = tool_indices[:-keep_recent_tools]
  cleared = 0
  for idx in candidates:
    content = messages[idx]["content"]
    if len(content) < min_chars or "[surgically cleared" in content:
      continue
    first_line = content.splitlines()[0][:180] if content else ""
    messages[idx]["content"] = (
        f"{first_line}\n[surgically cleared {len(content):,} chars of older tool "
        "output to save context; verified facts belong in external state — "
        "re-read the specific file/section if needed]"
    )
    cleared += 1
  return cleared


class LLMClient:
  """Unified streaming client with caching, effort tiering, and error recovery."""

  def __init__(self, session: taskbridge.Session) -> None:
    self.session = session
    self.model = os.environ.get("MODEL_NAME", "")
    self.cache_mark = "claude" in self.model.lower()
    self.output_ceiling = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    self.compact_at_tokens = int(os.environ.get("COMPACT_AT_TOKENS", "180000"))
    self.default_effort = os.environ.get("REASONING_EFFORT") or (
        "max" if any(m in self.model.lower() for m in MAX_EFFORT_MODELS) else "high"
    )
    self.token_limit_param = "max_completion_tokens"
    self.supports_effort = True
    self.supports_stream_options = True
    self.use_streaming = os.environ.get("USE_STREAMING", "1").strip().lower() not in ("0", "false", "no")
    try:
      self.hard_max_usd = float(os.environ.get("HARD_MAX_TASK_USD", "0") or "0")
    except ValueError:
      self.hard_max_usd = 0.0
    self.usage = UsageTracker(self.model)
    self.client = openai.AsyncOpenAI(
        base_url=os.environ.get("MODEL_BASE_URL"),
        api_key=os.environ.get("MODEL_API_KEY") or "none",
        max_retries=0,
        timeout=1200,
    )

  def _resolve_effort(self, tier: str | None) -> str | None:
    if not self.supports_effort:
      return None
    level = (tier or self.default_effort).strip().lower()
    is_max_model = any(m in self.model.lower() for m in MAX_EFFORT_MODELS)
    if level in ("xhigh", "max"):
      return "max" if is_max_model else "high"
    if level in ("high", "medium", "low"):
      if level == "high" and is_max_model and tier is None:
        return "max"
      return level
    return self.default_effort

  @staticmethod
  def _coalesce_user_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merges any adjacent `role="user"` turns so strict Gemini/Claude gateways never HTTP-400."""
    out: list[dict[str, Any]] = []
    for m in messages:
      if out and m.get("role") == "user" and out[-1].get("role") == "user":
        prev_c = out[-1].get("content")
        cur_c = m.get("content")
        if isinstance(prev_c, list) or isinstance(cur_c, list):
          p_list = list(prev_c) if isinstance(prev_c, list) else ([{"type": "text", "text": str(prev_c)}] if prev_c else [])
          c_list = list(cur_c) if isinstance(cur_c, list) else ([{"type": "text", "text": str(cur_c)}] if cur_c else [])
          out[-1] = {**out[-1], "content": p_list + c_list}
        else:
          out[-1] = {**out[-1], "content": f"{prev_c or ''}\n\n{cur_c or ''}".strip()}
      else:
        out.append(m)
    return out

  def _mark_cache(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Coalesces turns and marks breakpoints for Claude prompt caching safely."""
    out = self._coalesce_user_turns(messages)
    if not self.cache_mark or not out:
      return out
    targets = {0, len(out) - 1}
    if len(out) > 2:
      targets.add(1)
    for idx in sorted(targets):
      m = out[idx]
      content = m.get("content")
      if isinstance(content, str) and content:
        out[idx] = {
            **m,
            "content": [{
                "type": "text",
                "text": content,
                "cache_control": {"type": "ephemeral"},
            }],
        }
      elif isinstance(content, list) and content:
        parts = [dict(p) if isinstance(p, dict) else p for p in content]
        if isinstance(parts[-1], dict):
          parts[-1]["cache_control"] = {"type": "ephemeral"}
        out[idx] = {**m, "content": parts}
      elif m.get("role") == "tool" and not content:
        # Never put top-level cache_control on content=None assistant tool_call messages (Anthropic 400!)
        out[idx] = {**m, "content": [{"type": "text", "text": "(empty)", "cache_control": {"type": "ephemeral"}}]}
    return out

  async def _nonstream_once(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]] | None,
      tool_choice: str,
      effort: str | None,
      max_output: int,
      timeout_sec: float | None,
  ) -> StreamReply:
    kwargs: dict[str, Any] = {
        "model": self.model,
        "messages": self._mark_cache(messages),
        "stream": False,
        self.token_limit_param: max_output,
    }
    if tools:
      kwargs["tools"] = tools
      kwargs["tool_choice"] = tool_choice
    resolved_effort = self._resolve_effort(effort)
    if resolved_effort:
      kwargs["reasoning_effort"] = resolved_effort

    coro = self.client.chat.completions.create(**kwargs)
    resp = await asyncio.wait_for(coro, timeout=max(5.0, timeout_sec)) if timeout_sec is not None else await coro

    reply = StreamReply()
    reply.usage = resp.usage
    choice = resp.choices[0]
    reply.finish = choice.finish_reason
    msg = choice.message
    reply.text = msg.content or ""
    dumped = msg.model_dump(exclude_none=True)
    # Preserve raw provider fields (e.g. Gemini thought_signature, Claude thinking_blocks)
    reply._raw_message = _drop_unsigned_thinking(dumped)
    for i, tc in enumerate(msg.tool_calls or []):
      tc_dump = tc.model_dump(exclude_none=True)
      fn_dump = tc_dump.get("function") or {}
      reply.calls[i] = {
          "id": tc.id or f"call_{i}",
          "name": tc.function.name or "",
          "arguments": tc.function.arguments or "",
          "extra": {k: v for k, v in tc_dump.items() if k not in CALL_FIELDS},
          "function_extra": {k: v for k, v in fn_dump.items() if k not in FUNCTION_FIELDS},
      }
    return reply

  async def _stream_once(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]] | None,
      tool_choice: str,
      effort: str | None,
      max_output: int,
      timeout_sec: float | None,
  ) -> StreamReply:
    kwargs: dict[str, Any] = {
        "model": self.model,
        "messages": self._mark_cache(messages),
        "stream": True,
        self.token_limit_param: max_output,
    }
    if self.supports_stream_options:
      kwargs["stream_options"] = {"include_usage": True}
    if tools:
      kwargs["tools"] = tools
      kwargs["tool_choice"] = tool_choice  # strictly "auto" or "none" (Claude 400 rule)
    resolved_effort = self._resolve_effort(effort)
    if resolved_effort:
      kwargs["reasoning_effort"] = resolved_effort

    reply = StreamReply()

    async def _consume() -> StreamReply:
      stream = await self.client.chat.completions.create(**kwargs)
      async with stream:
        async for chunk in stream:
          err = getattr(chunk, "error", None) or (
              (getattr(chunk, "model_extra", None) or {}).get("error")
          )
          if err:
            msg = str(err.get("message") if isinstance(err, dict) else getattr(err, "message", err))
            kind = err.get("type") if isinstance(err, dict) else getattr(err, "type", None)
            code = err.get("code") if isinstance(err, dict) else getattr(err, "code", None)
            if {kind, code} & BAD_REQUEST or CONTEXT_FULL.search(msg):
              raise StreamBadRequest(msg)
            raise StreamCut(f"stream error: {msg}")
          if getattr(chunk, "usage", None):
            reply.usage = chunk.usage
          if not chunk.choices:
            continue
          choice = chunk.choices[0]
          if choice.finish_reason:
            reply.finish = choice.finish_reason
          delta = choice.delta
          if delta is None:
            continue
          if delta.content:
            reply.text += delta.content
          rc = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
          if isinstance(rc, str) and rc:
            reply.reasoning += rc
          extra = _extra_fields(delta, DELTA_FIELDS)
          for k, v in extra.items():
            reply.extra[k] = _merged(reply.extra.get(k), v, k)
          for tc in delta.tool_calls or []:
            reply.add_call(tc)
      if reply.finish is None and not reply.text and not reply.calls:
        raise StreamCut("stream ended without finish_reason or content")
      return reply

    if timeout_sec is not None:
      return await asyncio.wait_for(_consume(), timeout=max(5.0, timeout_sec))
    return await _consume()

  async def complete(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]] | None = None,
      *,
      tool_choice: str = "auto",
      effort: str | None = None,
      reserve_sec: float = 180.0,
      max_output: int | None = None,
  ) -> StreamReply:
    """Streams one turn with automatic 400/429/5xx/context recovery & usage logging."""
    waits = iter(RETRY_WAITS)
    out_limit = min(max_output or self.output_ceiling, self.output_ceiling)

    while True:
      if self.hard_max_usd > 0 and self.usage.estimated_usd >= self.hard_max_usd:
        await self.session.log(
            f"llm: HARD_MAX_TASK_USD (${self.hard_max_usd:.2f}) reached "
            f"(spent ~${self.usage.estimated_usd:.2f}); stopping cleanly"
        )
        raise OutOfTime(f"hard USD cap ${self.hard_max_usd:.2f} reached")
      left = self.session.time_left()
      if left is not None and left <= reserve_sec:
        raise OutOfTime(f"only {left:.0f}s left (reserve {reserve_sec:.0f}s)")
      call_timeout = None if left is None else min(1200.0, max(10.0, left - reserve_sec))

      try:
        # Proactively cap accumulated base64 blueprint images to prevent multi-sheet payload bloat
        prune_old_images(messages, keep_recent_images=4)
        if self.use_streaming:
          reply = await self._stream_once(
              messages, tools, tool_choice, effort, out_limit, call_timeout
          )
        else:
          reply = await self._nonstream_once(
              messages, tools, tool_choice, effort, out_limit, call_timeout
          )
      except asyncio.TimeoutError:
        raise OutOfTime("model call hit step timeout") from None
      except (openai.OpenAIError, ConnectionError, OSError) as exc:
        status = getattr(exc, "status_code", None)
        text = str(exc)

        # Some Vertex AI trial accounts reject streamGenerateContent at high effort
        # with 403 while permitting non-streaming generateContent -> auto-fallback!
        if status == 403 and self.use_streaming:
          self.use_streaming = False
          await self.session.log(
              "llm: 403 on streaming call; falling back to non-streaming mode"
          )
          continue

        # Handle 400 / BadRequest adaptations without blindly retrying unchanged
        if status == 400 or isinstance(exc, StreamBadRequest):
          if CONTEXT_FULL.search(text) or any(
              k in text.lower() for k in ("payload", "entity too large", "too many images", "request size")
          ):
            pruned_imgs = prune_old_images(messages, keep_recent_images=1)
            cleared = surgical_clear_tool_results(messages, keep_recent_tools=3, min_chars=500)
            if pruned_imgs > 0 or cleared > 0:
              await self.session.log(
                  f"llm: context/payload full -> pruned {pruned_imgs} image(s) & cleared {cleared} tool outputs"
              )
              continue
            if out_limit > MIN_OUTPUT:
              out_limit = max(MIN_OUTPUT, out_limit // 2)
              await self.session.log(f"llm: shrinking max_output to {out_limit}")
              continue
          if "stream_options" in text.lower() and self.supports_stream_options:
            self.supports_stream_options = False
            await self.session.log("llm: endpoint rejected stream_options; disabling")
            continue
          if "reasoning_effort" in text.lower() and UNSUPPORTED.search(text) and self.supports_effort:
            self.supports_effort = False
            await self.session.log("llm: endpoint rejected reasoning_effort; disabling")
            continue
          if "max_completion_tokens" in text.lower() and self.token_limit_param == "max_completion_tokens":
            self.token_limit_param = "max_tokens"
            await self.session.log("llm: switching max_completion_tokens -> max_tokens")
            continue
          if "max_tokens" in text.lower() and out_limit > MIN_OUTPUT:
            out_limit = max(MIN_OUTPUT, out_limit // 2)
            await self.session.log(f"llm: lowering output limit to {out_limit}")
            continue
          if ("valid json" in text.lower() or "invalid_argument" in text.lower()) and len(messages) > 3:
            # Drop any trailing deferred multimodal user turn + malformed assistant+tool exchange cleanly
            if len(messages) > 3 and messages[-1].get("role") == "user" and isinstance(messages[-1].get("content"), list):
              messages.pop()
            while len(messages) > 3 and messages[-1].get("role") == "tool":
              messages.pop()
            if len(messages) > 3 and messages[-1].get("role") == "assistant":
              messages.pop()
            messages.append({
                "role": "user",
                "content": (
                    "Your previous tool call produced malformed JSON or hit an output limit. "
                    "Retry cleanly with valid, compact JSON arguments (write large scripts in parts using append=true)."
                ),
            })
            await self.session.log("llm: recovered from 400 malformed-JSON turn by rolling back last exchange")
            continue
          raise

        # Transient errors (429, 5xx, dropped stream, connection resets)
        wait = next(waits, None)
        retryable = (
            isinstance(exc, (StreamCut, ConnectionError, OSError, openai.APIConnectionError, openai.APITimeoutError))
            or status in (None, 408, 409, 429)
            or (isinstance(status, int) and status >= 500)
        )
        if not retryable or wait is None:
          raise
        if left is not None and left - reserve_sec <= wait + 5:
          raise OutOfTime("no time left for backoff retry") from None
        await self.session.log(f"llm: transient error ({text[:180]}); retrying in {wait}s")
        await asyncio.sleep(wait)
        continue

      # Record usage & report to evaluator
      if reply.usage is not None:
        inp = getattr(reply.usage, "prompt_tokens", 0) or 0
        out = getattr(reply.usage, "completion_tokens", 0) or 0
        details = getattr(reply.usage, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", 0) or 0
        self.usage.record(inp, out, cached)
        await self.session.usage(self.model, inp, out, cached)
        if inp > self.compact_at_tokens:
          surgical_clear_tool_results(messages, keep_recent_tools=6, min_chars=1800)

      return reply
