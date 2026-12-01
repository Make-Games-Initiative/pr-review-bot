"""HTTP client for the GPU worker indexing service."""

from __future__ import annotations

import logging

import httpx
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class IndexRequest(BaseModel):
    repo_url: str
    branch: str
    repo_name: str


class IndexResult(BaseModel):
    status: str  # "completed" or "failed"
    repo_name: str
    branch: str
    files_indexed: int = 0
    symbols_extracted: int = 0
    elapsed_seconds: float = 0.0
    error: str | None = None


class WorkerClient:
    """HTTP client that sends index requests to the GPU worker."""

    def __init__(self, worker_url: str, timeout: float = 600, token: str = ""):
        self.worker_url = worker_url.rstrip("/")
        self.timeout = timeout
        self.token = token

    async def request_index(
        self, repo_url: str, branch: str, repo_name: str
    ) -> IndexResult:
        """POST /index to GPU worker. Blocks until indexing completes."""
        request = IndexRequest(repo_url=repo_url, branch=branch, repo_name=repo_name)

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.worker_url}/index",
                json=request.model_dump(),
                headers={"Authorization": f"Bearer {self.token}"} if self.token else {},
            )
            response.raise_for_status()
            return IndexResult(**response.json())

    async def health_check(self) -> bool:
        """Check if the GPU worker is reachable."""
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(f"{self.worker_url}/health")
                return response.status_code == 200
        except Exception:
            return False
