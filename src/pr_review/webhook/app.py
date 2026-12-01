"""FastAPI webhook listener for GitHub PR events."""

from __future__ import annotations

import logging

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from pr_review.config import AppSettings
from pr_review.orchestrator.coordinator import ReviewCoordinator
from pr_review.webhook.github_types import PullRequestEvent
from pr_review.webhook.signature import verify_webhook_signature

logger = logging.getLogger(__name__)

# Values shipped in .env.example / docs; never accept them as a real secret.
_PLACEHOLDER_SECRETS = {"your-webhook-secret-here", "changeme", "secret"}


def _check_webhook_secret(secret: str) -> None:
    """Refuse to start without a real webhook secret."""
    if not secret or secret.strip().lower() in _PLACEHOLDER_SECRETS:
        raise RuntimeError(
            "GITHUB_WEBHOOK_SECRET is empty or still the example placeholder; "
            "set it to the secret configured on the GitHub App."
        )

app = FastAPI(title="PR Review Webhook Listener")

# Initialized on startup
_settings: AppSettings | None = None
_coordinator: ReviewCoordinator | None = None


@app.on_event("startup")
async def startup():
    global _settings, _coordinator
    _settings = AppSettings()
    _check_webhook_secret(_settings.github_webhook_secret)
    _coordinator = ReviewCoordinator(_settings)
    logger.info("PR Review webhook listener started")


@app.get("/health")
async def health():
    return {"status": "healthy"}


@app.post("/webhook")
async def handle_webhook(request: Request, background_tasks: BackgroundTasks):
    """Handle GitHub webhook events."""
    assert _settings is not None
    assert _coordinator is not None

    body = await request.body()

    # Verify signature
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not verify_webhook_signature(body, signature, _settings.github_webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid signature")

    # Check event type
    event_type = request.headers.get("X-GitHub-Event", "")
    if event_type != "pull_request":
        return {"status": "ignored", "reason": f"event type: {event_type}"}

    # Parse event
    import json
    payload = json.loads(body)
    event = PullRequestEvent(**payload)

    # Handle PR merge → notify tech debt tracker
    if event.is_merged:
        logger.info(
            "PR merged: %s #%d by %s",
            event.repo_full_name, event.pr_number, event.sender.login,
        )
        background_tasks.add_task(_notify_merge, event)
        return {"status": "merge_notified", "pr": event.pr_number, "repo": event.repo_full_name}

    if not event.should_review:
        return {"status": "ignored", "reason": f"action: {event.action}"}

    logger.info(
        "Received PR event: %s #%d (%s) by %s",
        event.repo_full_name, event.pr_number, event.action, event.pull_request.user.login,
    )

    # Queue review as background task (respond to GitHub within 10s)
    background_tasks.add_task(_run_review, event)

    return {"status": "accepted", "pr": event.pr_number, "repo": event.repo_full_name}


async def _run_review(event: PullRequestEvent):
    """Background task that runs the full review pipeline."""
    assert _coordinator is not None
    try:
        review_url = await _coordinator.review_pr(event)
        if review_url:
            logger.info("Review completed: %s", review_url)
        else:
            logger.info("Review skipped for %s #%d", event.repo_full_name, event.pr_number)
    except Exception:
        logger.exception(
            "Review failed for %s #%d", event.repo_full_name, event.pr_number
        )


async def _notify_merge(event: PullRequestEvent):
    """Background task that notifies the tech debt tracker of a merge."""
    assert _settings is not None

    if not _settings.tech_debt_tracker_url:
        return

    try:
        from pr_review.integrations.tech_debt_client import TechDebtClient
        client = TechDebtClient(_settings.tech_debt_tracker_url)
        await client.notify_merge(
            repo=event.repo_full_name,
            pr_number=event.pr_number,
            merge_sha=event.head_sha,
            merged_by=event.sender.login,
        )
        logger.info("Tech debt tracker notified of merge: %s #%d", event.repo_full_name, event.pr_number)
    except Exception:
        logger.warning(
            "Failed to notify tech debt tracker of merge: %s #%d",
            event.repo_full_name, event.pr_number,
            exc_info=True,
        )


def main():
    """Entry point for the pr-review command."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    settings = AppSettings()
    uvicorn.run(app, host=settings.listen_host, port=settings.listen_port)


if __name__ == "__main__":
    main()
