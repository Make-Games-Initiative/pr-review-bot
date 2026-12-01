"""GPU Worker: Stateless indexing service that runs on a GPU machine.

Security: ``POST /index`` clones arbitrary URLs and rsyncs results to a storage
host, so it requires a shared bearer token (``WORKER_TOKEN``) and the server binds
to 127.0.0.1 unless ``WORKER_HOST`` says otherwise. Only expose it on a trusted
network.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import shutil
import tempfile
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)


class WorkerSettings(BaseSettings):
    model_config = {"env_prefix": "WORKER_", "extra": "ignore"}

    rsync_target: str = ""  # e.g. user@storage-host:/data/pr-review/srclight-dbs
    srclight_binary: str = "srclight"
    embed_model: str = "qwen3-embedding"
    token: str = ""  # shared secret; clients send "Authorization: Bearer <token>"
    host: str = "127.0.0.1"
    port: int = 8800


# owner/repo, as GitHub allows it (no path separators beyond the single slash)
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# Git branch names: no leading dash (option injection), no "..", no whitespace
_BRANCH_RE = re.compile(r"^(?!-)(?!.*\.\.)[A-Za-z0-9._/-]+$")


class IndexRequest(BaseModel):
    repo_url: str
    branch: str
    repo_name: str  # owner/repo


def _validate_request(req: IndexRequest) -> None:
    parts = req.repo_name.split("/")
    if not _REPO_NAME_RE.match(req.repo_name) or any(p in (".", "..") for p in parts):
        raise HTTPException(status_code=422, detail="invalid repo_name")
    if not _BRANCH_RE.match(req.branch):
        raise HTTPException(status_code=422, detail="invalid branch")
    if not req.repo_url.startswith("https://"):
        raise HTTPException(status_code=422, detail="repo_url must be an https:// URL")


async def _require_token(authorization: str = Header(default="")) -> None:
    assert _settings is not None
    expected = _settings.token
    if not expected:
        raise HTTPException(status_code=503, detail="worker token not configured")
    supplied = authorization[len("Bearer "):] if authorization.startswith("Bearer ") else ""
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid token")


class IndexResponse(BaseModel):
    status: str  # "completed" or "failed"
    repo_name: str
    branch: str
    files_indexed: int = 0
    symbols_extracted: int = 0
    elapsed_seconds: float = 0.0
    error: str | None = None


app = FastAPI(title="PR Review GPU Worker")
_settings: WorkerSettings | None = None


@app.on_event("startup")
async def startup():
    global _settings
    _settings = WorkerSettings()
    logger.info("GPU Worker started (embed_model=%s)", _settings.embed_model)
    if not _settings.token:
        logger.warning("WORKER_TOKEN is not set; /index will refuse all requests")


@app.get("/health")
async def health():
    """Health check — verify GPU worker is alive and ollama is reachable."""
    ollama_ok = await _check_ollama()
    return {"status": "healthy", "ollama": ollama_ok}


@app.post("/index", response_model=IndexResponse, dependencies=[Depends(_require_token)])
async def index_repo(req: IndexRequest) -> IndexResponse:
    """Clone a repo, index with srclight + embeddings, upload to the storage host."""
    assert _settings is not None
    _validate_request(req)
    import time
    start = time.monotonic()

    work_dir = Path(tempfile.mkdtemp(prefix="pr-review-index-"))

    try:
        # 1. Clone
        repo_dir = work_dir / "repo"
        logger.info("Cloning %s branch %s", req.repo_url, req.branch)
        await _run_cmd([
            "git", "clone", "--depth=1", "-b", req.branch,
            "--", req.repo_url, str(repo_dir),
        ])

        # 2. Index with srclight
        logger.info("Indexing %s with embed=%s", req.repo_name, _settings.embed_model)
        index_output = await _run_cmd([
            _settings.srclight_binary, "index", str(repo_dir),
            "--embed", _settings.embed_model,
        ])
        logger.info("Index output: %s", index_output[:500])

        # Parse stats from srclight output
        files_indexed = 0
        symbols_extracted = 0
        for line in index_output.splitlines():
            if "files" in line.lower() and "indexed" in line.lower():
                parts = line.split()
                for p in parts:
                    if p.isdigit():
                        files_indexed = int(p)
                        break
            if "symbols" in line.lower():
                parts = line.split()
                for p in parts:
                    if p.isdigit():
                        symbols_extracted = int(p)
                        break

        # 3. Upload .srclight/ to the storage host via rsync
        srclight_dir = repo_dir / ".srclight"
        if not srclight_dir.exists():
            return IndexResponse(
                status="failed", repo_name=req.repo_name, branch=req.branch,
                error="No .srclight directory produced",
                elapsed_seconds=time.monotonic() - start,
            )

        if _settings.rsync_target:
            target = f"{_settings.rsync_target}/{req.repo_name}/.srclight/"
            logger.info("Uploading to %s", target)
            await _run_cmd([
                "rsync", "-az", "--delete",
                f"{srclight_dir}/",
                target,
            ])

        elapsed = time.monotonic() - start
        logger.info(
            "Index complete: %s (%.1fs, %d files, %d symbols)",
            req.repo_name, elapsed, files_indexed, symbols_extracted,
        )

        return IndexResponse(
            status="completed",
            repo_name=req.repo_name,
            branch=req.branch,
            files_indexed=files_indexed,
            symbols_extracted=symbols_extracted,
            elapsed_seconds=elapsed,
        )

    except Exception as e:
        elapsed = time.monotonic() - start
        logger.exception("Index failed for %s: %s", req.repo_name, e)
        return IndexResponse(
            status="failed",
            repo_name=req.repo_name,
            branch=req.branch,
            error=str(e),
            elapsed_seconds=elapsed,
        )
    finally:
        # Cleanup
        shutil.rmtree(work_dir, ignore_errors=True)


async def _run_cmd(cmd: list[str]) -> str:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{stderr.decode()[:500]}")
    return stdout.decode()


async def _check_ollama() -> bool:
    try:
        import httpx
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get("http://localhost:11434/api/tags")
            return resp.status_code == 200
    except Exception:
        return False


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    settings = WorkerSettings()
    uvicorn.run(app, host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
