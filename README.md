# pull-request-review

A self-hosted GitHub pull request reviewer. When a PR is opened or updated, a webhook
service clones the repository, runs static analysis, runs several Claude Code reviewers in
parallel, merges their findings, and posts a single GitHub review with inline comments.

## How it works

1. **Webhook** (`pr-review`, FastAPI on port 8080) receives `pull_request` events and
   verifies the `X-Hub-Signature-256` signature.
2. **Static tools**: semgrep, gitleaks and trivy run over the changed code.
3. **Language reviewers**: one headless Claude Code process per language found in the diff
   (Python, TypeScript, React, Rust, WebGPU/WGSL, plus an AWS CDK overlay). Prompts live in
   `src/pr_review/masters/`.
4. **Cross-cutting reviewers**: security, testing, blast radius, code quality and
   dependencies. Prompts live in `src/pr_review/agents/`.
5. **Merge**: findings are deduplicated, filtered by confidence, and posted as one review.
   The review requests changes when a finding meets the repo's blocking severity.
   A markdown copy is written to `$STORAGE_ROOT/reviews/<owner>/<repo>/pr-<N>.md`.

Optionally, a separate GPU worker (`pr-review-worker`, port 8800) indexes the repository with
[srclight](https://pypi.org/project/srclight/) and Ollama embeddings so reviewers can query
the code base through MCP. Without the worker, reviews still run.

## Requirements

- Python 3.12+
- `claude` (Claude Code CLI) and `gh` (GitHub CLI) on `PATH`
- semgrep, gitleaks and trivy on `PATH` for static analysis
- A GitHub App (App ID, private key, installation ID, webhook secret) or a personal access
  token for local testing
- An Anthropic API key when running in Docker
- Optional: Ollama with an embedding model and srclight for the indexing worker

`Dockerfile.reviewer` builds an image with all reviewer dependencies installed.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # fill in your values
```

Run the tests:

```bash
pytest
```

Run the webhook service:

```bash
pr-review
```

See `docs/DEPLOYMENT.md` for a full deployment (Docker container, GPU worker as a systemd
service, and an HTTPS tunnel or reverse proxy for the webhook). The webhook listener
refuses to start without a real `GITHUB_WEBHOOK_SECRET`, and the worker's `/index`
endpoint requires a shared `WORKER_TOKEN` and binds to 127.0.0.1 by default.

## Example: review a PR from the command line

The `pr-review-test` command runs the pipeline against a real PR. By default it prints the
review and does not post it.

```bash
pr-review-test https://github.com/owner/repo/pull/123
pr-review-test owner/repo#123 --skip-masters --model sonnet --max-budget 1.00
pr-review-test owner/repo#123 --post        # post the review to GitHub
```

## Per-repository configuration

Place `.ai-review.yml` in the root of a reviewed repository to enable or disable agents,
ignore paths, and set the confidence threshold, blocking severity, model and budget. See
`.ai-review.yml.example`.

## License

MIT. See `LICENSE`.
