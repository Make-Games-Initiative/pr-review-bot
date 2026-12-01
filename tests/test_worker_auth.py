"""Tests for the GPU worker's authentication and input validation."""

import pytest
from fastapi.testclient import TestClient

import worker.app as worker_app
from pr_review.webhook.app import _check_webhook_secret

VALID = {
    "repo_url": "https://github.com/octo-org/example.git",
    "branch": "main",
    "repo_name": "octo-org/example",
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("WORKER_TOKEN", "test-token")
    with TestClient(worker_app.app) as c:
        yield c


def _auth(token="test-token"):
    return {"Authorization": f"Bearer {token}"}


def test_index_requires_token(client):
    assert client.post("/index", json=VALID).status_code == 401
    assert client.post("/index", json=VALID, headers=_auth("wrong")).status_code == 401


def test_index_refuses_when_token_unset(monkeypatch):
    monkeypatch.delenv("WORKER_TOKEN", raising=False)
    with TestClient(worker_app.app) as c:
        assert c.post("/index", json=VALID, headers=_auth("")).status_code == 503


@pytest.mark.parametrize("field,value", [
    ("repo_name", "../../etc"),
    ("repo_name", "owner/.."),
    ("repo_name", "owner/repo/extra"),
    ("branch", "--upload-pack=x"),
    ("branch", "a..b"),
    ("repo_url", "file:///etc"),
    ("repo_url", "--config=x"),
])
def test_index_rejects_bad_input(client, field, value):
    body = dict(VALID, **{field: value})
    assert client.post("/index", json=body, headers=_auth()).status_code == 422


def test_health_is_open(client, monkeypatch):
    async def fake_check():
        return False
    monkeypatch.setattr(worker_app, "_check_ollama", fake_check)
    assert client.get("/health").status_code == 200


def test_default_bind_is_loopback(monkeypatch):
    monkeypatch.delenv("WORKER_HOST", raising=False)
    assert worker_app.WorkerSettings().host == "127.0.0.1"


@pytest.mark.parametrize("secret", ["", "your-webhook-secret-here"])
def test_webhook_refuses_placeholder_secret(secret):
    with pytest.raises(RuntimeError):
        _check_webhook_secret(secret)


def test_webhook_accepts_real_secret():
    _check_webhook_secret("a-real-random-secret-value")
