"""Example Python hooks: pre_request, post_response and test.

The project root is on sys.path during a run, so ``from scripts...`` is a
normal Python import.  No JavaScript runtime is involved.
"""

from __future__ import annotations

from scripts.crypto_helpers import build_signing_payload


def pre_request(ctx) -> None:
    key = ctx.vars.get("signing_key")
    signature = ctx.crypto.hmac_sha256(message=build_signing_payload(), key=key)
    ctx.request.set_header("X-Signature", signature)
    ctx.request.set_header("X-Request-Id", "demo-request")
    ctx.vars.set("last_signature", signature)
    ctx.logger.info("signed request with HMAC-SHA256")


def post_response(ctx) -> None:
    echoed = ctx.response.json().get("headers", {})
    ctx.data["signature_matches"] = echoed.get("X-Signature") == ctx.vars.get("last_signature")


def test(ctx) -> None:
    assert ctx.data.get("signature_matches") is True, "server did not echo the expected signature"
    assert ctx.response.status == 200
    assert ctx.crypto.sha256("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
