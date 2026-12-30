"""Pure helper module imported by scripts/signing.py using a normal Python import."""

from __future__ import annotations

import json


def build_signing_payload() -> str:
    """Canonical payload signed by the example pre-request hook."""

    return json.dumps(
        {"method": "GET", "path": "/headers"},
        sort_keys=True,
        separators=(",", ":"),
    )
