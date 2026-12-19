"""OpenAI-compatible chat completions client with tool calling and retries.

Reads connection settings from environment variables (never from the repo):

    ML_LLM_BASE_URL   e.g. https://host/v1
    ML_LLM_API_KEY    bearer token
    ML_LLM_MODEL      model name, e.g. step-5

Only the Python standard library is used so the client works in minimal envs.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass
class LLMConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    timeout: int = 120
    max_retries: int = 5
    backoff_base: float = 2.0

    @classmethod
    def from_env(cls, model: str | None = None) -> LLMConfig:
        base = os.environ.get("ML_LLM_BASE_URL", "").strip()
        key = os.environ.get("ML_LLM_API_KEY", "").strip()
        name = (model or os.environ.get("ML_LLM_MODEL", "")).strip()
        if not base or not key or not name:
            raise LLMError("缺少 LLM 配置：请设置 ML_LLM_BASE_URL / ML_LLM_API_KEY / ML_LLM_MODEL")
        return cls(base_url=base.rstrip("/"), api_key=key, model=name)

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"


class LLMClient:
    def __init__(self, config: LLMConfig):
        self.config = config

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = 512,
        response_format: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if response_format:
            payload["response_format"] = response_format
        if extra:
            payload.update(extra)

        data = self._post(payload)
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"LLM 响应缺少 choices: {str(data)[:300]}")
        choice = choices[0]
        message = choice.get("message") or {}
        tool_calls = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            tool_calls.append({
                "id": tc.get("id") or f"call_{len(tool_calls)}",
                "name": fn.get("name", ""),
                "arguments": fn.get("arguments") or "{}",
            })
        return {
            "content": message.get("content") or "",
            "tool_calls": tool_calls,
            "finish_reason": choice.get("finish_reason"),
            "usage": data.get("usage") or {},
            "model": data.get("model") or self.config.model,
            "message": message,
        }

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
            "User-Agent": "meta-lens-llm-client",
        }
        last: Exception | None = None
        for attempt in range(1, self.config.max_retries + 1):
            req = urllib.request.Request(self.config.endpoint, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                    return json.loads(raw)
            except urllib.error.HTTPError as exc:
                text = exc.read().decode("utf-8", "replace")
                last = LLMError(f"LLM HTTP {exc.code}: {text[:300]}", status=exc.code, body=text)
                transient = exc.code in (408, 409, 425, 429, 500, 502, 503, 504)
                if exc.code == 400 and any(k in text.lower() for k in ("temporarily unavailable", "rate limit", "overloaded")):
                    transient = True
                if not transient:
                    raise last from exc
            except Exception as exc:  # noqa: BLE001
                last = exc
            if attempt < self.config.max_retries:
                time.sleep(min(self.config.backoff_base * (2 ** (attempt - 1)), 30))
        raise LLMError(f"LLM 请求失败（重试 {self.config.max_retries} 次）: {last}")
