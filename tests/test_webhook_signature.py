"""Tests for GitHub webhook signature verification."""

import hashlib
import hmac

from pr_review.webhook.signature import verify_webhook_signature

SECRET = "test-webhook-secret"
PAYLOAD = b'{"action": "opened", "number": 1}'


def _make_signature(payload: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class TestVerifyWebhookSignature:
    def test_valid_signature(self):
        sig = _make_signature(PAYLOAD, SECRET)
        assert verify_webhook_signature(PAYLOAD, sig, SECRET) is True

    def test_invalid_signature(self):
        assert verify_webhook_signature(PAYLOAD, "sha256=invalid", SECRET) is False

    def test_wrong_secret(self):
        sig = _make_signature(PAYLOAD, "wrong-secret")
        assert verify_webhook_signature(PAYLOAD, sig, SECRET) is False

    def test_missing_prefix(self):
        digest = hmac.new(SECRET.encode("utf-8"), PAYLOAD, hashlib.sha256).hexdigest()
        assert verify_webhook_signature(PAYLOAD, digest, SECRET) is False

    def test_empty_payload(self):
        sig = _make_signature(b"", SECRET)
        assert verify_webhook_signature(b"", sig, SECRET) is True

    def test_tampered_payload(self):
        sig = _make_signature(PAYLOAD, SECRET)
        tampered = PAYLOAD + b"extra"
        assert verify_webhook_signature(tampered, sig, SECRET) is False
