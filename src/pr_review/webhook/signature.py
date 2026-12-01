"""Verify GitHub webhook HMAC-SHA256 signatures."""

from __future__ import annotations

import hashlib
import hmac


def verify_webhook_signature(payload: bytes, signature: str, secret: str) -> bool:
    """Verify the X-Hub-Signature-256 header against the payload.

    Args:
        payload: Raw request body bytes.
        signature: Value of the X-Hub-Signature-256 header (e.g., "sha256=abc123...").
        secret: The webhook secret configured in GitHub.

    Returns:
        True if the signature is valid.
    """
    if not signature.startswith("sha256="):
        return False

    expected = hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()

    received = signature[len("sha256="):]
    return hmac.compare_digest(expected, received)
