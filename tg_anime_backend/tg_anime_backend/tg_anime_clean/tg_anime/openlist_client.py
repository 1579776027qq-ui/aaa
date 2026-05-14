"""OpenList / AList HTTP client.

Used by the proxy to:
- list directory contents (so we can show the file tree in the App)
- get the *real* streaming URL for a file (which for cloud-disk drivers
  like Quark is a short-lived signed CDN URL we hand to ExoPlayer)
- force-refresh a directory after a fresh transfer (so newly-saved files
  show up immediately instead of after the next cache cycle)

OpenList speaks the AList v3 HTTP API. Two endpoint families are used:

    POST /api/auth/login    -> token (placed in Authorization header)
    POST /api/fs/list       -> {content: [{name, size, is_dir, modified}]}
    POST /api/fs/get        -> {raw_url, sign, ...}

The token expires (48h default). We re-login on 401.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)


@dataclass
class OpenListEntry:
    name: str
    size: int
    is_dir: bool
    modified: str
    sign: str | None = None  # required for direct file URLs in proxied mode


class OpenListClient:
    def __init__(self, base_url: str, username: str, password: str,
                 *, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self._token: str | None = None
        self._lock = asyncio.Lock()
        self._timeout = timeout

    # ---------------------------------------------------------------- auth

    async def _login(self) -> str:
        url = f"{self.base_url}/api/auth/login"
        async with httpx.AsyncClient(timeout=self._timeout) as c:
            r = await c.post(url, json={
                "username": self.username,
                "password": self.password,
            })
            r.raise_for_status()
            j = r.json()
        if j.get("code") != 200:
            raise RuntimeError(f"openlist login failed: {j}")
        return j["data"]["token"]

    async def _auth_headers(self) -> dict[str, str]:
        async with self._lock:
            if self._token is None:
                self._token = await self._login()
        return {"Authorization": self._token}

    async def _post_with_retry(self, path: str, body: dict) -> dict:
        url = f"{self.base_url}{path}"
        headers = await self._auth_headers()
        async with httpx.AsyncClient(timeout=self._timeout) as c:
            r = await c.post(url, json=body, headers=headers)
            j = r.json() if r.content else {}
            if j.get("code") == 401:
                # Token expired — drop and retry once.
                log.info("openlist token expired, re-logging in")
                async with self._lock:
                    self._token = None
                headers = await self._auth_headers()
                r = await c.post(url, json=body, headers=headers)
                j = r.json()
            r.raise_for_status()
        if j.get("code") != 200:
            raise RuntimeError(f"openlist {path} failed: {j}")
        return j.get("data") or {}

    # ---------------------------------------------------------------- fs

    async def list_path(
        self,
        path: str,
        *,
        page: int = 1,
        per_page: int = 200,
        refresh: bool = False,
        password: str = "",
    ) -> list[OpenListEntry]:
        data = await self._post_with_retry("/api/fs/list", {
            "path": path,
            "password": password,
            "page": page,
            "per_page": per_page,
            "refresh": refresh,
        })
        content = data.get("content") or []
        return [
            OpenListEntry(
                name=item["name"],
                size=int(item.get("size") or 0),
                is_dir=bool(item.get("is_dir")),
                modified=item.get("modified") or "",
                sign=item.get("sign"),
            )
            for item in content
        ]

    async def get_raw_url(self, path: str, *, password: str = "") -> str:
        """Return the real streaming URL OpenList resolves for ``path``.

        For Quark / Aliyun drivers this is a signed CDN URL good for ~30 min.
        For local-disk / WebDAV drivers it may be a relative URL — we
        absolutise it.
        """
        data = await self._post_with_retry("/api/fs/get", {
            "path": path,
            "password": password,
        })
        raw = data.get("raw_url") or ""
        if not raw:
            raise RuntimeError(f"openlist /fs/get returned no raw_url for {path}")
        # Some drivers return paths like "/d/foo/bar" — make absolute against
        # the OpenList base.
        if raw.startswith("/"):
            raw = f"{self.base_url}{raw}"
        return raw

    async def refresh_path(self, path: str) -> None:
        """Force OpenList to re-scan ``path`` (clear its file-list cache).

        Equivalent to clicking "Refresh" in the OpenList UI for that folder.
        """
        await self.list_path(path, refresh=True)


__all__ = ["OpenListClient", "OpenListEntry"]
