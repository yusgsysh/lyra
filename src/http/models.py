"""Shared HTTP execution models."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from lyra.config import TimeoutConfig
from lyra.http.retry import IDEMPOTENT_METHODS, RetryPolicy
from lyra.core.response import Response

__all__ = ["HTTPClientConfig", "HTTPResult", "IDEMPOTENT_METHODS", "RetryPolicy", "Timeout"]

@dataclass(frozen=True, slots=True)
class Timeout:
    connect: float
    read: float
    write: float
    pool: float

    @classmethod
    def from_config(cls, value: float | TimeoutConfig) -> Timeout:
        if isinstance(value, TimeoutConfig):
            return cls(value.connect, value.read, value.write, value.pool)
        return cls(float(value), float(value), float(value), float(value))

    def capped(self, seconds: float) -> Timeout:
        """Clamp every phase to a remaining wall-clock budget."""

        bound = max(seconds, 0.001)
        return Timeout(
            connect=min(self.connect, bound),
            read=min(self.read, bound),
            write=min(self.write, bound),
            pool=min(self.pool, bound),
        )

    def to_httpx(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.connect,
            read=self.read,
            write=self.write,
            pool=self.pool,
        )


@dataclass(frozen=True, slots=True)
class HTTPClientConfig:
    timeout: Timeout
    retry: RetryPolicy
    follow_redirects: bool = True
    verify: bool | str = True
    proxy: str | None = None
    trust_env: bool = False
    max_upload_bytes: int | None = 100 * 1024 * 1024
    user_agent: str = "lyra/0.1.0"


@dataclass(frozen=True, slots=True)
class HTTPResult:
    response: Response
    attempts: int
    duration_ms: float
    response_time_ms: float | None = None
