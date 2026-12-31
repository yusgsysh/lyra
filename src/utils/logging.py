"""Logging helpers.

Framework code never uses the root logger directly.  CLI commands configure a
single ``lyra`` logger with a Rich handler and a redaction filter; workers
receive a :class:`ContextLogger` bound to the shared :class:`Redactor`.
"""

from __future__ import annotations

import logging
from typing import Any

from lyra.utils.redaction import Redactor

LOGGER_NAME = "lyra"


class RedactingFilter(logging.Filter):
    """Redact messages, arguments and exception text before emission."""

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self.redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive against bad args
            message = str(record.msg)
        record.msg = self.redactor.redact_text(message)
        record.args = ()
        if record.exc_info and not record.exc_text:
            # Handlers format exc_info lazily (after this filter runs), so
            # pre-format the traceback here to redact it before emission.
            record.exc_text = self.redactor.redact_text(
                logging.Formatter().formatException(record.exc_info)
            )
        elif record.exc_text:
            record.exc_text = self.redactor.redact_text(record.exc_text)
        return True


def configure_logging(redactor: Redactor, *, verbose: bool = False) -> logging.Logger:
    """Configure and return the ``lyra`` logger for a CLI run."""

    from rich.console import Console
    from rich.logging import RichHandler

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = RichHandler(
        console=Console(stderr=True),
        show_time=False,
        show_path=False,
        markup=False,
        rich_tracebacks=False,
        log_time_format="%H:%M:%S",
    )
    handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    handler.addFilter(RedactingFilter(redactor))
    logger.addHandler(handler)
    return logger


class ContextLogger:
    """Logger facade exposed to Python scripts as ``ctx.logger``."""

    def __init__(self, logger: logging.Logger, redactor: Redactor, prefix: str = "") -> None:
        self._logger = logger
        self._redactor = redactor
        self._prefix = prefix

    def _format(self, message: object, args: tuple[object, ...]) -> str:
        text = str(message)
        if args:
            try:
                text = text % args
            except (TypeError, ValueError):
                text = f"{text} {' '.join(map(str, args))}"
        if self._prefix:
            text = f"[{self._prefix}] {text}"
        return self._redactor.redact_text(text)

    def debug(self, message: object, *args: object, **kwargs: Any) -> None:
        self._logger.debug(self._format(message, args), **kwargs)

    def info(self, message: object, *args: object, **kwargs: Any) -> None:
        self._logger.info(self._format(message, args), **kwargs)

    def warning(self, message: object, *args: object, **kwargs: Any) -> None:
        self._logger.warning(self._format(message, args), **kwargs)

    def error(self, message: object, *args: object, **kwargs: Any) -> None:
        self._logger.error(self._format(message, args), **kwargs)

    def exception(self, message: object, *args: object, **kwargs: Any) -> None:
        self._logger.error(self._format(message, args), **kwargs)
