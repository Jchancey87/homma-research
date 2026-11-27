"""
LLM Transport Layer.

Deep module handling sync & async OpenAI-compatible client initialization,
model routing (fast vs deep), HTTP headers, retry/fallback, Pydantic structured
outputs (response_format), multimodal image inputs, XML prompt-injection
guardrails, and SSE token streaming. Supports dependency injection.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from typing import Any, AsyncIterator, List, Optional, Type, TypeVar

from openai import AsyncOpenAI, OpenAI
from pydantic import BaseModel

from config import Config

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

_DEFAULT_HEADERS = {
    "HTTP-Referer": "https://github.com/jchancey87/Analysis-App",
    "X-Title": "Trading Journal Analysis App",
}

_TRANSIENT_MARKERS = (
    "429",
    "rate limit",
    "timeout",
    "timed out",
    "temporarily unavailable",
    "502",
    "503",
    "504",
    "connection",
)


def _is_transient_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _TRANSIENT_MARKERS)


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _encode_image_to_data_url(image_ref: str) -> str:
    """Accept an existing data:/http(s): URL or encode a local file path to data URL."""
    if image_ref.startswith(("data:", "http://", "https://")):
        return image_ref
    ext = os.path.splitext(image_ref)[1].lower().lstrip(".")
    mime = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
    }.get(ext, "image/png")
    with open(image_ref, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("utf-8")
    return f"data:{mime};base64,{b64}"


def _build_response_format(response_model: Type[BaseModel]) -> dict:
    """Build OpenAI/OpenRouter compatible JSON Schema response_format."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": response_model.__name__,
            "strict": False,
            "schema": response_model.model_json_schema(),
        },
    }


def _check_budget():
    try:
        from fastapi_app.rate_limit import check_daily_token_budget
    except Exception:
        return
    check_daily_token_budget()


def _record_usage(prompt_toks: Any, comp_toks: Any) -> None:
    try:
        from fastapi_app.rate_limit import record_llm_token_usage
    except Exception:
        return
    total_toks = int(prompt_toks or 0) + int(comp_toks or 0)
    if total_toks > 0:
        record_llm_token_usage(total_toks)


class LLMTransport:
    """
    Handles sync & async transport calls to OpenAI-compatible LLM providers
    (Groq, OpenRouter, etc.). Supports injected clients for zero-network testing.
    """

    def __init__(
        self,
        client: Optional[OpenAI] = None,
        deep_client: Optional[OpenAI] = None,
        async_client: Optional[AsyncOpenAI] = None,
        async_deep_client: Optional[AsyncOpenAI] = None,
        max_retries: int = 2,
        retry_base_delay: float = 1.0,
    ):
        self._client = client
        self._deep_client = deep_client
        self._async_client = async_client
        self._async_deep_client = async_deep_client
        self._max_retries = max_retries
        self._retry_base_delay = retry_base_delay

    # ── Client accessors ────────────────────────────────────────────────────

    def get_client(self) -> OpenAI:
        if self._client is None:
            self._client = OpenAI(
                api_key=Config.LLM_API_KEY,
                base_url=Config.LLM_BASE_URL,
                timeout=Config.LLM_TIMEOUT_SECONDS,
                default_headers=_DEFAULT_HEADERS,
            )
        return self._client

    def get_deep_client(self) -> OpenAI:
        if self._deep_client is None:
            api_key = Config.DEEP_LLM_API_KEY or Config.LLM_API_KEY
            base_url = Config.DEEP_LLM_BASE_URL if Config.DEEP_LLM_API_KEY else Config.LLM_BASE_URL
            self._deep_client = OpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=Config.LLM_TIMEOUT_SECONDS,
                default_headers=_DEFAULT_HEADERS,
            )
        return self._deep_client

    def get_async_client(self) -> AsyncOpenAI:
        if self._async_client is None:
            self._async_client = AsyncOpenAI(
                api_key=Config.LLM_API_KEY,
                base_url=Config.LLM_BASE_URL,
                timeout=Config.LLM_TIMEOUT_SECONDS,
                default_headers=_DEFAULT_HEADERS,
            )
        return self._async_client

    def get_async_deep_client(self) -> AsyncOpenAI:
        if self._async_deep_client is None:
            api_key = Config.DEEP_LLM_API_KEY or Config.LLM_API_KEY
            base_url = Config.DEEP_LLM_BASE_URL if Config.DEEP_LLM_API_KEY else Config.LLM_BASE_URL
            self._async_deep_client = AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=Config.LLM_TIMEOUT_SECONDS,
                default_headers=_DEFAULT_HEADERS,
            )
        return self._async_deep_client

    # ── Request building ────────────────────────────────────────────────────

    def _resolve_model(self, model_tier: str, model_override: Optional[str] = None) -> str:
        if model_override:
            return model_override
        if model_tier == "vision":
            return Config.VISION_MODEL
        if model_tier == "deep" and Config.DEEP_LLM_API_KEY:
            return Config.DEEP_LLM_MODEL
        return Config.LLM_MODEL

    def _build_kwargs(
        self,
        prompt: str,
        system_prompt: str,
        model_name: str,
        temperature: float,
        max_tokens: Optional[int],
        response_format: Optional[dict] = None,
        response_model: Optional[Type[BaseModel]] = None,
        images: Optional[List[str]] = None,
    ) -> dict:
        if "<untrusted_" in (prompt or ""):
            from backend.llm.sanitizer import with_injection_guardrail
            system_prompt = with_injection_guardrail(system_prompt)

        messages: List[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        if images:
            content: List[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for img in images:
                try:
                    data_url = _encode_image_to_data_url(img)
                    content.append({"type": "image_url", "image_url": {"url": data_url}})
                except Exception as exc:
                    log.warning("[LLM] Skipping unreadable image %s: %s", img, exc)
            messages.append({"role": "user", "content": content})
        else:
            messages.append({"role": "user", "content": prompt})

        kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens:
            kwargs["max_tokens"] = max_tokens

        if response_format is not None:
            kwargs["response_format"] = response_format
        elif response_model is not None:
            kwargs["response_format"] = _build_response_format(response_model)

        return kwargs

    # ── Sync execution ──────────────────────────────────────────────────────

    def _call_with_retries(self, client: OpenAI, kwargs: dict) -> object:
        _check_budget()

        last_exc: Optional[Exception] = None
        for attempt in range(self._max_retries + 1):
            t0 = time.monotonic()
            try:
                resp = client.chat.completions.create(**kwargs)
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                usage = getattr(resp, "usage", None)
                prompt_toks = getattr(usage, "prompt_tokens", None) if usage else None
                comp_toks = getattr(usage, "completion_tokens", None) if usage else None
                _record_usage(prompt_toks, comp_toks)
                log.info(
                    "[LLM] model=%s latency_ms=%d prompt_tokens=%s completion_tokens=%s",
                    kwargs.get("model"),
                    elapsed_ms,
                    prompt_toks,
                    comp_toks,
                )
                return resp
            except Exception as exc:
                last_exc = exc
                if attempt < self._max_retries and _is_transient_error(exc):
                    delay = self._retry_base_delay * (2 ** attempt)
                    log.warning(
                        "[LLM] transient error on model=%s (attempt %d/%d): %s — retrying in %.1fs",
                        kwargs.get("model"),
                        attempt + 1,
                        self._max_retries + 1,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise
        raise last_exc  # pragma: no cover

    def chat(
        self,
        prompt: str,
        system_prompt: str = "",
        model_tier: str = "fast",
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        response_format: Optional[dict] = None,
        response_model: Optional[Type[BaseModel]] = None,
        images: Optional[List[str]] = None,
        model_override: Optional[str] = None,
    ) -> str:
        """
        Execute chat completion against target model tier ('fast', 'deep', or 'vision').
        Returns response text string.
        """
        client = self.get_deep_client() if model_tier == "deep" else self.get_client()
        model_name = self._resolve_model(model_tier, model_override=model_override)
        kwargs = self._build_kwargs(
            prompt=prompt,
            system_prompt=system_prompt,
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            response_model=response_model,
            images=images,
        )

        try:
            resp = self._call_with_retries(client, kwargs)
            return resp.choices[0].message.content or ""
        except Exception as primary_exc:
            if type(primary_exc).__name__ == "LLMBudgetExceededError":
                raise
            # If json_schema was rejected by provider, retry once with json_object
            if (
                response_model is not None
                and isinstance(kwargs.get("response_format"), dict)
                and kwargs["response_format"].get("type") == "json_schema"
                and "response_format" in str(primary_exc).lower()
            ):
                relaxed_kwargs = {**kwargs, "response_format": {"type": "json_object"}}
                try:
                    resp = self._call_with_retries(client, relaxed_kwargs)
                    return resp.choices[0].message.content or ""
                except Exception:
                    pass
            fallback_model = getattr(Config, "LLM_FALLBACK_MODEL", "")
            if fallback_model and fallback_model != model_name:
                log.warning(
                    "[LLM] primary model=%s failed (%s); falling back to %s",
                    model_name,
                    primary_exc,
                    fallback_model,
                )
                fallback_kwargs = {**kwargs, "model": fallback_model}
                resp = self._call_with_retries(self.get_client(), fallback_kwargs)
                return resp.choices[0].message.content or ""
            raise

    def chat_structured(
        self,
        prompt: str,
        response_model: Type[T],
        system_prompt: str = "",
        model_tier: str = "fast",
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        images: Optional[List[str]] = None,
    ) -> T:
        """Execute sync chat completion and parse/validate into a Pydantic model."""
        raw = self.chat(
            prompt=prompt,
            system_prompt=system_prompt,
            model_tier=model_tier,
            temperature=temperature,
            max_tokens=max_tokens,
            response_model=response_model,
            images=images,
        )
        cleaned = _strip_json_fences(raw)
        return response_model.model_validate_json(cleaned)

    # ── Async execution ─────────────────────────────────────────────────────

    async def _acall_with_retries(self, client: AsyncOpenAI, kwargs: dict) -> object:
        _check_budget()

        last_exc: Optional[Exception] = None
        for attempt in range(self._max_retries + 1):
            t0 = time.monotonic()
            try:
                resp = await client.chat.completions.create(**kwargs)
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                usage = getattr(resp, "usage", None)
                prompt_toks = getattr(usage, "prompt_tokens", None) if usage else None
                comp_toks = getattr(usage, "completion_tokens", None) if usage else None
                _record_usage(prompt_toks, comp_toks)
                log.info(
                    "[LLM async] model=%s latency_ms=%d prompt_tokens=%s completion_tokens=%s",
                    kwargs.get("model"),
                    elapsed_ms,
                    prompt_toks,
                    comp_toks,
                )
                return resp
            except Exception as exc:
                last_exc = exc
                if attempt < self._max_retries and _is_transient_error(exc):
                    delay = self._retry_base_delay * (2 ** attempt)
                    log.warning(
                        "[LLM async] transient error on model=%s (attempt %d/%d): %s — retrying in %.1fs",
                        kwargs.get("model"),
                        attempt + 1,
                        self._max_retries + 1,
                        exc,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise
        raise last_exc  # pragma: no cover

    async def achat(
        self,
        prompt: str,
        system_prompt: str = "",
        model_tier: str = "fast",
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        response_format: Optional[dict] = None,
        response_model: Optional[Type[BaseModel]] = None,
        images: Optional[List[str]] = None,
        model_override: Optional[str] = None,
    ) -> str:
        """
        Execute async chat completion against target model tier ('fast', 'deep', 'vision').
        Returns response text string.
        """
        client = self.get_async_deep_client() if model_tier == "deep" else self.get_async_client()
        model_name = self._resolve_model(model_tier, model_override=model_override)
        kwargs = self._build_kwargs(
            prompt=prompt,
            system_prompt=system_prompt,
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            response_model=response_model,
            images=images,
        )

        try:
            resp = await self._acall_with_retries(client, kwargs)
            return resp.choices[0].message.content or ""
        except Exception as primary_exc:
            if type(primary_exc).__name__ == "LLMBudgetExceededError":
                raise
            if (
                response_model is not None
                and isinstance(kwargs.get("response_format"), dict)
                and kwargs["response_format"].get("type") == "json_schema"
                and "response_format" in str(primary_exc).lower()
            ):
                relaxed_kwargs = {**kwargs, "response_format": {"type": "json_object"}}
                try:
                    resp = await self._acall_with_retries(client, relaxed_kwargs)
                    return resp.choices[0].message.content or ""
                except Exception:
                    pass
            fallback_model = getattr(Config, "LLM_FALLBACK_MODEL", "")
            if fallback_model and fallback_model != model_name:
                log.warning(
                    "[LLM async] primary model=%s failed (%s); falling back to %s",
                    model_name,
                    primary_exc,
                    fallback_model,
                )
                fallback_kwargs = {**kwargs, "model": fallback_model}
                resp = await self._acall_with_retries(self.get_async_client(), fallback_kwargs)
                return resp.choices[0].message.content or ""
            raise

    async def achat_structured(
        self,
        prompt: str,
        response_model: Type[T],
        system_prompt: str = "",
        model_tier: str = "fast",
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        images: Optional[List[str]] = None,
    ) -> T:
        """Execute async chat completion and validate into a Pydantic model."""
        raw = await self.achat(
            prompt=prompt,
            system_prompt=system_prompt,
            model_tier=model_tier,
            temperature=temperature,
            max_tokens=max_tokens,
            response_model=response_model,
            images=images,
        )
        cleaned = _strip_json_fences(raw)
        return response_model.model_validate_json(cleaned)

    async def astream_chat(
        self,
        prompt: str,
        system_prompt: str = "",
        model_tier: str = "deep",
        temperature: float = 0.4,
        max_tokens: Optional[int] = None,
        images: Optional[List[str]] = None,
        model_override: Optional[str] = None,
    ) -> AsyncIterator[str]:
        """
        Stream completion token deltas asynchronously for SSE StreamingResponse.
        Falls back to Config.LLM_FALLBACK_MODEL if the stream fails to start.
        """
        _check_budget()

        client = self.get_async_deep_client() if model_tier == "deep" else self.get_async_client()
        model_name = self._resolve_model(model_tier, model_override=model_override)
        kwargs = self._build_kwargs(
            prompt=prompt,
            system_prompt=system_prompt,
            model_name=model_name,
            temperature=temperature,
            max_tokens=max_tokens,
            images=images,
        )
        kwargs["stream"] = True

        async def _open_stream(target_client: AsyncOpenAI, target_kwargs: dict):
            last_exc: Optional[Exception] = None
            for attempt in range(self._max_retries + 1):
                try:
                    return await target_client.chat.completions.create(**target_kwargs)
                except Exception as exc:
                    last_exc = exc
                    if attempt < self._max_retries and _is_transient_error(exc):
                        delay = self._retry_base_delay * (2 ** attempt)
                        await asyncio.sleep(delay)
                        continue
                    raise
            raise last_exc  # pragma: no cover

        t0 = time.monotonic()
        used_model = model_name
        try:
            stream = await _open_stream(client, kwargs)
        except Exception as primary_exc:
            if type(primary_exc).__name__ == "LLMBudgetExceededError":
                raise
            fallback_model = getattr(Config, "LLM_FALLBACK_MODEL", "")
            if fallback_model and fallback_model != model_name:
                log.warning(
                    "[LLM stream] primary model=%s failed (%s); falling back to %s",
                    model_name,
                    primary_exc,
                    fallback_model,
                )
                used_model = fallback_model
                stream = await _open_stream(
                    self.get_async_client(), {**kwargs, "model": fallback_model}
                )
            else:
                raise

        emitted_chars = 0
        prompt_toks = None
        comp_toks = None
        async for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage:
                prompt_toks = getattr(usage, "prompt_tokens", prompt_toks)
                comp_toks = getattr(usage, "completion_tokens", comp_toks)
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            text = getattr(delta, "content", None) if delta else None
            if text:
                emitted_chars += len(text)
                yield text

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        if prompt_toks is None and comp_toks is None and emitted_chars > 0:
            # Estimate completion tokens (~4 chars/token) when provider omits stream usage
            comp_toks = max(1, emitted_chars // 4)
        _record_usage(prompt_toks, comp_toks)
        log.info(
            "[LLM stream] model=%s latency_ms=%d chars=%d prompt_tokens=%s completion_tokens=%s",
            used_model,
            elapsed_ms,
            emitted_chars,
            prompt_toks,
            comp_toks,
        )
