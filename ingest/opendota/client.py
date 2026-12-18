"""OpenDota HTTP 客户端：令牌桶限速 + 指数退避 + 请求统计。

限速依据：OpenDota 免费额度约 60 请求/分钟、2000 请求/天（https://docs.opendota.com/#section/Introduction/Limits）。
客户端不假设额度，全部通过配置控制，并把实际观测到的 429 次数写入采集报告。
"""
from __future__ import annotations

import json
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

BASE = "https://api.opendota.com/api"


@dataclass
class RateLimiter:
    """令牌桶：rate 个/分钟，burst 允许突发。"""

    rate_per_min: float = 55.0
    burst: int = 5
    _tokens: float = field(default_factory=float)
    _last: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self._tokens = float(self.burst)

    def acquire(self) -> float:
        """阻塞直到拿到令牌，返回等待秒数。"""
        with self._lock:
            now = time.monotonic()
            self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate_per_min / 60.0)
            self._last = now
            if self._tokens >= 1:
                self._tokens -= 1
                return 0.0
            need = (1 - self._tokens) * 60.0 / self.rate_per_min
        time.sleep(need)
        with self._lock:
            self._tokens = 0.0
            self._last = time.monotonic()
        return need


@dataclass
class Stats:
    requests: int = 0
    retries: int = 0
    throttled: int = 0
    errors: int = 0
    bytes: int = 0
    wait_s: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {"requests": self.requests, "retries": self.retries, "throttled_429": self.throttled,
                "errors": self.errors, "bytes": self.bytes, "total_wait_s": round(self.wait_s, 1),
                "effective_rpm": round(self.requests / max(self.wait_s / 60, 1e-9), 1) if self.requests else 0}


class OpenDotaClient:
    def __init__(self, rate_per_min: float = 55.0, burst: int = 5, timeout: float = 30.0,
                 transport: httpx.BaseTransport | None = None, max_retries: int = 5) -> None:
        self.limiter = RateLimiter(rate_per_min, burst)
        self.stats = Stats()
        self.max_retries = max_retries
        self._client = httpx.Client(base_url=BASE, timeout=timeout, transport=transport,
                                    headers={"User-Agent": "meta-lens/0.1 (research; contact: local)"})

    def close(self) -> None:
        self._client.close()

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            self.stats.wait_s += self.limiter.acquire()
            try:
                r = self._client.get(path, params=params)
                self.stats.requests += 1
                if r.status_code == 429:
                    self.stats.throttled += 1
                    sleep = min(60.0, 2.0 ** attempt + random.random())
                    self.stats.wait_s += sleep
                    time.sleep(sleep)
                    continue
                if r.status_code >= 500:
                    self.stats.errors += 1
                    sleep = min(30.0, 2.0 ** attempt + random.random())
                    self.stats.wait_s += sleep
                    time.sleep(sleep)
                    continue
                r.raise_for_status()
                self.stats.bytes += len(r.content)
                return r.json()
            except (httpx.HTTPError, json.JSONDecodeError) as e:  # noqa: PERF203
                last_exc = e
                self.stats.errors += 1
                self.stats.retries += 1
                time.sleep(min(30.0, 1.5 ** attempt + random.random()))
        raise RuntimeError(f"OpenDota 请求失败（重试 {self.max_retries} 次）：{path} {params} -> {last_exc!r}")

    # ---- 业务接口 ----
    def hero_stats(self) -> list[dict]:
        return self.get("/heroStats")

    def pro_players(self) -> list[dict]:
        return self.get("/proPlayers")

    def player_matches(self, account_id: int, limit: int = 100,
                       less_than_match_id: int | None = None) -> list[dict]:
        params: dict[str, Any] = {"limit": limit}
        if less_than_match_id:
            params["less_than_match_id"] = less_than_match_id
        return self.get(f"/players/{account_id}/matches", params)

    def public_matches(self, less_than_match_id: int | None = None) -> list[dict]:
        params = {"less_than_match_id": less_than_match_id} if less_than_match_id else {}
        return self.get("/publicMatches", params)

    def match(self, match_id: int) -> dict:
        return self.get(f"/matches/{match_id}")


def make_fake_transport(pages: dict[str, list[list[dict]]], statuses: list[int] | None = None
                        ) -> tuple[httpx.BaseTransport, Callable[[], int]]:
    """测试用：按 path 返回预置分页，并统计请求次数。"""
    counter = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        if statuses and counter["n"] - 1 < len(statuses) and statuses[counter["n"] - 1] == 429:
            return httpx.Response(429, json={"error": "rate limited"})
        path = request.url.path.replace("/api", "", 1)
        page = counter["n"] - 1
        seq = pages.get(path, [[]])
        body = seq[min(page, len(seq) - 1)]
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler), lambda: counter["n"]
