"""``.env`` parsing and construction of the environment variable layer."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lyra.config import EnvironmentConfig
from lyra.core.exceptions import ConfigError

_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def _find_closing_quote(text: str, quote: str) -> int:
    """Return the index of the closing quote, respecting backslash escapes."""

    index = 1
    while index < len(text):
        char = text[index]
        if quote == '"' and char == "\\":
            index += 2
            continue
        if char == quote:
            return index
        index += 1
    return -1


_DOUBLE_QUOTE_ESCAPES = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    '"': '"',
    "\\": "\\",
}


def _unescape_double_quoted(text: str) -> str:
    """Decode the supported double-quote escapes in a single pass.

    A single pass matters for inputs like ``\\\\n`` (an escaped backslash
    followed by ``n``), which must stay literal rather than becoming a
    newline through chained replacements.
    """

    pieces: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\" and index + 1 < length:
            escaped = text[index + 1]
            mapped = _DOUBLE_QUOTE_ESCAPES.get(escaped)
            if mapped is not None:
                pieces.append(mapped)
                index += 2
                continue
        pieces.append(char)
        index += 1
    return "".join(pieces)


@dataclass(frozen=True, slots=True)
class EnvValue:
    name: str
    value: str
    origin: str


def parse_dotenv_text(text: str) -> dict[str, str]:
    """Parse a simple ``.env`` document.

    Supports ``export`` prefixes, ``#`` comments, single and double quoted
    values and ``\\n``/``\\t``/``\\\\`` escapes in double quotes.
    """

    values: dict[str, str] = {}
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _ENV_LINE_RE.match(line)
        if not match:
            raise ConfigError(f"Invalid .env line {line_no}: {raw_line!r}")
        key, raw_value = match.group(1), match.group(2).strip()
        if not raw_value:
            values[key] = ""
            continue
        quote = raw_value[0]
        if quote in ("'", '"'):
            end = _find_closing_quote(raw_value, quote)
            if end == -1:
                raise ConfigError(f"Unterminated quoted value in .env line {line_no}")
            trailing = raw_value[end + 1 :].strip()
            if trailing and not trailing.startswith("#"):
                raise ConfigError(f"Unexpected text after quoted value in .env line {line_no}")
            inner = raw_value[1:end]
            if quote == '"':
                inner = _unescape_double_quoted(inner)
            values[key] = inner
        else:
            # Strip an unquoted trailing comment preceded by whitespace.
            parts = re.split(r"\s+#", raw_value, maxsplit=1)
            values[key] = parts[0].rstrip()
    return values


def load_dotenv_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot read env file {path}: {exc}") from exc
    return parse_dotenv_text(text)


def build_environment_values(
    config: EnvironmentConfig | None,
    *,
    dotenv: Mapping[str, str] | None = None,
    dotenv_origin: str = "environment:.env",
    extra_dotenv: Mapping[str, str] | None = None,
    extra_dotenv_origin: str = "environment:env_file",
    process_env: Mapping[str, str] | None = None,
) -> list[EnvValue]:
    """Build ordered environment values (lowest precedence first).

    Precedence: ``.env`` < environment-specific env file < ``inject_env`` from
    the process environment < environment YAML ``variables``.
    """

    process = process_env if process_env is not None else os.environ
    ordered: dict[str, EnvValue] = {}
    for key, value in (dotenv or {}).items():
        ordered[key] = EnvValue(key, str(value), dotenv_origin)
    for key, value in (extra_dotenv or {}).items():
        ordered[key] = EnvValue(key, str(value), extra_dotenv_origin)
    if config is not None:
        for name, env_key in config.inject_env.items():
            if env_key in process:
                ordered[name] = EnvValue(name, process[env_key], f"environment:os:{env_key}")
        for key, value in config.variables.items():
            ordered[key] = EnvValue(key, value, "environment:yaml")
    return list(ordered.values())


def env_value_to_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
