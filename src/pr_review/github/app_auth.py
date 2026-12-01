"""GitHub App authentication — exchange private key for short-lived installation tokens."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import httpx
import jwt

logger = logging.getLogger(__name__)

# Installation tokens last 1 hour; refresh 5 minutes early.
TOKEN_REFRESH_MARGIN = 5 * 60


class GitHubAppAuth:
    """Manage GitHub App authentication and installation token lifecycle.

    Usage:
        auth = GitHubAppAuth(app_id=12345, private_key_path="/path/to/key.pem")
        token = await auth.get_installation_token(installation_id)
        # Use token for API calls. It auto-refreshes when expired.
    """

    def __init__(
        self,
        app_id: int,
        private_key_path: str | Path,
        installation_id: int | None = None,
    ):
        self.app_id = app_id
        self.private_key = Path(private_key_path).read_text()
        self.installation_id = installation_id

        # Cached token state
        self._token: str | None = None
        self._token_expires_at: float = 0

    def _generate_jwt(self) -> str:
        """Generate a short-lived JWT signed with the app's private key."""
        now = int(time.time())
        payload = {
            "iat": now - 60,  # issued at (60s clock skew buffer)
            "exp": now + (10 * 60),  # expires in 10 minutes (GitHub max)
            "iss": str(self.app_id),
        }
        return jwt.encode(payload, self.private_key, algorithm="RS256")

    async def get_installation_token(self, installation_id: int | None = None) -> str:
        """Get a valid installation token, refreshing if expired.

        Args:
            installation_id: Override the default installation ID.

        Returns:
            A short-lived GitHub installation access token.
        """
        inst_id = installation_id or self.installation_id
        if not inst_id:
            raise ValueError(
                "installation_id required — either pass it or set it in the constructor. "
                "Find it at: https://github.com/settings/apps → your app → Installations"
            )

        # Return cached token if still valid
        if self._token and time.time() < self._token_expires_at - TOKEN_REFRESH_MARGIN:
            return self._token

        # Exchange JWT for installation token
        app_jwt = self._generate_jwt()

        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"https://api.github.com/app/installations/{inst_id}/access_tokens",
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            response.raise_for_status()
            data = response.json()

        self._token = data["token"]
        # Parse expiration: "2024-01-01T00:00:00Z"
        from datetime import datetime, timezone
        expires_str = data.get("expires_at", "")
        if expires_str:
            expires_dt = datetime.fromisoformat(expires_str.replace("Z", "+00:00"))
            self._token_expires_at = expires_dt.timestamp()
        else:
            # Fallback: assume 1 hour from now
            self._token_expires_at = time.time() + 3600

        logger.info(
            "GitHub App installation token refreshed (installation=%d, expires_in=%.0fm)",
            inst_id,
            (self._token_expires_at - time.time()) / 60,
        )
        return self._token

    async def get_installations(self) -> list[dict]:
        """List all installations of this app. Useful for finding installation IDs."""
        app_jwt = self._generate_jwt()

        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://api.github.com/app/installations",
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            response.raise_for_status()
            return response.json()

    async def get_installation_for_repo(self, repo_full_name: str) -> int | None:
        """Find the installation ID for a specific repo."""
        installations = await self.get_installations()
        # For each installation, check if the repo is accessible
        for inst in installations:
            inst_id = inst["id"]
            token = await self.get_installation_token(inst_id)
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    f"https://api.github.com/repos/{repo_full_name}",
                    headers={
                        "Authorization": f"token {token}",
                        "Accept": "application/vnd.github+json",
                    },
                )
                if resp.status_code == 200:
                    return inst_id
        return None
