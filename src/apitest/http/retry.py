"""Retry policy: idempotency awareness and backoff calculation."""

from __future__ import annotations

from dataclasses import dataclass

from apitest.config import RetryConfig

IDEMPOTENT_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS", "TRACE"})


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Resolved retry settings for one request.

    Non-idempotent methods (POST, PATCH) never retry unless
    ``retry_non_idempotent`` is explicitly enabled.  Script, extraction and
    assertion failures occur outside the transport retry loop.
    """

    attempts: int = 1
    delay: float = 0.0
    backoff: float = 1.0
    max_delay: float | None = None
    retry_statuses: tuple[int, ...] = ()
    retry_non_idempotent: bool = False

    @classmethod
    def from_config(cls, config: RetryConfig | None) -> RetryPolicy:
        if config is None:
            return cls()
        return cls(
            attempts=config.attempts,
            delay=config.delay,
            backoff=config.backoff,
            max_delay=config.max_delay,
            retry_statuses=tuple(config.retry_statuses),
            retry_non_idempotent=config.retry_non_idempotent,
        )

    def allowed_attempts(self, method: str) -> int:
        if self.attempts <= 1:
            return 1
        if method.upper() in IDEMPOTENT_METHODS or self.retry_non_idempotent:
            return self.attempts
        return 1

    def delay_for(self, failed_attempt: int) -> float:
        """Delay before retrying after the given 1-based failed attempt."""

        delay = self.delay * (self.backoff ** max(failed_attempt - 1, 0))
        if self.max_delay is not None:
            delay = min(delay, self.max_delay)
        return max(delay, 0.0)
