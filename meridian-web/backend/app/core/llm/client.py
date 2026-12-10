"""OpenRouter LLM client with async streaming support."""

import logging
from typing import Optional, AsyncGenerator

import httpx
from openai import OpenAI, AsyncOpenAI

logger = logging.getLogger("meridian.llm")

# OpenRouter app-identification headers. MUST be ASCII-safe: HTTP header values
# are encoded as latin-1/ASCII, so a non-ASCII char (e.g. em-dash U+2014) raises
# at request time and silently breaks EVERY LLM call. Keep values ASCII-only.
# (Bug A — use ASCII hyphen "-", never "—".)
OPENROUTER_APP_HEADERS = {
    "HTTP-Referer": "https://github.com/meridian",
    "X-Title": "Meridian - AI Negotiation Helper",
}


# OpenRouter гео-блокирует IP прод-сервера (403 "Access denied by security policy") →
# egress через прокси в разрешённой стране, как у ElevenLabs (OPENROUTER_PROXY_URL).
# Клиенты общие на процесс, по одному на URL прокси: LLMClient создаётся на каждую
# встречу/модель/job, и свой httpx-клиент на каждый течёт соединениями.
_PROXY_TIMEOUT = httpx.Timeout(180.0, connect=15.0)
_proxied_sync: dict[str, httpx.Client] = {}
_proxied_async: dict[str, httpx.AsyncClient] = {}


def proxied_http_clients(proxy_url: str | None):
    """(sync, async) httpx-клиенты через прокси. Без прокси — (None, None)."""
    proxy = (proxy_url or "").strip()
    if not proxy:
        return None, None
    if proxy not in _proxied_sync:
        _proxied_sync[proxy] = httpx.Client(proxy=proxy, timeout=_PROXY_TIMEOUT)
    if proxy not in _proxied_async:
        _proxied_async[proxy] = httpx.AsyncClient(proxy=proxy, timeout=_PROXY_TIMEOUT)
    return _proxied_sync[proxy], _proxied_async[proxy]


def _field(obj, name: str):
    """Поле из объекта SDK или dict (для usage/choice); нет — None."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    value = getattr(obj, name, None)
    if value is None:
        extra = getattr(obj, "model_extra", None)
        if isinstance(extra, dict):
            value = extra.get(name)
    return value


def reasoning_body(effort: str | None) -> dict | None:
    """Тело `reasoning` для OpenRouter (None — ничего не отправляем)."""
    effort = (effort or "").strip()
    return {"effort": effort} if effort else None


def log_llm_usage(purpose: str, model: str, usage, finish_reason,
                  max_tokens: int | None = None) -> None:
    """Одна строка расхода токенов/стоимости на вызов. Текст промпта не логируем.

    Никогда не бросает: учёт не должен ломать вызов модели.
    """
    try:
        details = _field(usage, "completion_tokens_details")
        values = [
            _field(usage, "prompt_tokens"),
            _field(usage, "completion_tokens"),
            _field(details, "reasoning_tokens"),
            _field(usage, "cost"),
            finish_reason,
        ]
        shown = ["-" if v is None else v for v in values]
        logger.info(
            "[LLM usage] purpose=%s model=%s prompt=%s completion=%s reasoning=%s cost=%s finish=%s",
            purpose, model, *shown,
        )
        if finish_reason == "length":
            logger.warning(
                "[LLM usage] truncated purpose=%s model=%s max_tokens=%s",
                purpose, model, max_tokens if max_tokens is not None else "-",
            )
    except Exception:  # pragma: no cover - защитный контур
        pass


class LLMClient:
    """OpenRouter API client (OpenAI-compatible)."""

    def __init__(self, api_key: str, model: str = "google/gemini-3-flash-preview",
                 temperature: float = 0.7, max_tokens: int = 300,
                 base_url: str = "https://openrouter.ai/api/v1",
                 timeout: int = 30, proxy_url: str | None = None,
                 reasoning_effort: str | None = None, purpose: str = "llm"):
        self.model = model
        self.reasoning_effort = (reasoning_effort or "").strip() or None
        self.purpose = purpose
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

        headers = dict(OPENROUTER_APP_HEADERS)

        # Прокси берём из настроек, если явно не передан (тесты передают "").
        if proxy_url is None:
            from ...config import get_settings
            proxy_url = get_settings().openrouter_proxy_url
        sync_http, async_http = proxied_http_clients(proxy_url)
        self.proxy_enabled = sync_http is not None

        self.client = OpenAI(
            api_key=api_key, base_url=base_url, default_headers=headers,
            **({"http_client": sync_http} if sync_http else {}),
        )
        self.async_client = AsyncOpenAI(
            api_key=api_key, base_url=base_url, default_headers=headers,
            **({"http_client": async_http} if async_http else {}),
        )
        # Default system prompt; overridden by set_system_prompt()
        from .prompts import PromptBuilder
        self.system_prompt = PromptBuilder().system_prompt

    def set_system_prompt(self, prompt: str):
        """Set custom system prompt (e.g. from role data)."""
        self.system_prompt = prompt

    def _request_kwargs(self, prompt: str, max_tokens: int) -> dict:
        """Общие параметры запроса; reasoning уходит в extra_body только если задан."""
        kwargs: dict = dict(
            model=self.model,
            messages=[
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": prompt},
            ],
            max_tokens=max_tokens,
            temperature=self.temperature,
            timeout=self.timeout,
        )
        reasoning = reasoning_body(self.reasoning_effort)
        if reasoning:
            kwargs["extra_body"] = {"reasoning": reasoning}
        return kwargs

    def _log_usage(self, response, purpose: Optional[str], max_tokens: int) -> None:
        choices = getattr(response, "choices", None)
        finish = _field(choices[0], "finish_reason") if choices else None
        log_llm_usage(purpose or self.purpose, self.model,
                      getattr(response, "usage", None), finish, max_tokens)

    def get_suggestion(self, prompt: str,
                       max_tokens: Optional[int] = None,
                       purpose: Optional[str] = None) -> Optional[str]:
        """Get AI suggestion (non-streaming, sync)."""
        max_tokens = max_tokens or self.max_tokens
        try:
            response = self.client.chat.completions.create(
                **self._request_kwargs(prompt, max_tokens)
            )
            self._log_usage(response, purpose, max_tokens)
            return response.choices[0].message.content
        except Exception as e:
            logger.error("LLM error: %s", e)
            return None

    async def get_suggestion_async(self, prompt: str,
                                    max_tokens: Optional[int] = None,
                                    purpose: Optional[str] = None) -> Optional[str]:
        """Get AI suggestion (non-streaming, async)."""
        max_tokens = max_tokens or self.max_tokens
        try:
            response = await self.async_client.chat.completions.create(
                **self._request_kwargs(prompt, max_tokens)
            )
            self._log_usage(response, purpose, max_tokens)
            return response.choices[0].message.content
        except Exception as e:
            logger.error("LLM async error: %s", e)
            return None

    async def get_suggestion_streaming_async(
        self, prompt: str, max_tokens: Optional[int] = None,
        purpose: Optional[str] = None,
    ) -> AsyncGenerator[str, None]:
        """Get AI suggestion with streaming (async generator yielding accumulated text)."""
        max_tokens = max_tokens or self.max_tokens
        try:
            stream = await self.async_client.chat.completions.create(
                **self._request_kwargs(prompt, max_tokens), stream=True
            )

            full_response = ""
            usage = None
            finish = None
            async for chunk in stream:
                # usage OpenRouter присылает в последнем чанке (choices там может быть пуст)
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    usage = chunk_usage
                if chunk.choices:
                    choice_finish = _field(chunk.choices[0], "finish_reason")
                    if choice_finish:
                        finish = choice_finish
                    if chunk.choices[0].delta.content:
                        full_response += chunk.choices[0].delta.content
                        yield full_response

            log_llm_usage(purpose or self.purpose, self.model, usage, finish, max_tokens)

        except Exception as e:
            logger.error("LLM streaming error: %s", e)
