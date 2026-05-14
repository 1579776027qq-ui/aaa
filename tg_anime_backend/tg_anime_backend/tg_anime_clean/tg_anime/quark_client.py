"""Quark cloud-drive client.

The Quark web app has no public API. We talk to the same internal
``drive-pc.quark.cn`` endpoints the browser uses, authenticating with the
user's logged-in cookie. The cookie is read from
``cfg.tv.quark_cookie`` (a single ``name=value; ...`` string).

What we support:
- resolve a share URL (``https://pan.quark.cn/s/<id>``) + optional passcode
- list the files inside a share
- save the share into the user's own drive (this is async on Quark's side;
  we poll the task endpoint until done)

After save, the files appear under the user's "来自：分享" folder — which is
exactly the path the user has mounted in OpenList (``/quark/来自：分享``).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)

_SHARE_URL_RE = re.compile(r"https?://pan\.quark\.cn/s/([A-Za-z0-9]+)")

_BASE = "https://drive-pc.quark.cn"
_COMMON_PARAMS = {"pr": "ucpro", "fr": "pc"}
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


class QuarkError(RuntimeError):
    """Raised when Quark returns a non-zero `code`."""


@dataclass
class QuarkFile:
    fid: str
    name: str
    size: int
    is_dir: bool
    share_fid_token: str


@dataclass
class TransferResult:
    """Outcome of saving a share to the user's drive."""
    saved_names: list[str]    # top-level names that landed in /来自：分享/
    task_id: str
    duration_sec: float


def extract_pwd_id(share_url: str) -> str:
    """Pull the share id out of ``https://pan.quark.cn/s/<id>?...``."""
    m = _SHARE_URL_RE.search(share_url)
    if not m:
        raise ValueError(f"not a quark share url: {share_url}")
    return m.group(1)


class QuarkClient:
    """Minimal Quark cloud-drive client (share resolve + transfer)."""

    def __init__(self, cookie: str, *, timeout: float = 20.0):
        if not cookie or len(cookie) < 100:
            raise ValueError(
                "quark cookie looks empty/too short; expected the full "
                "browser cookie string from pan.quark.cn"
            )
        self.cookie = cookie.strip()
        self._timeout = timeout

    # --------------------------------------------------------------- low-level

    def _now_params(self) -> dict[str, str]:
        ms = str(int(time.time() * 1000))
        return {"__dt": ms, "__t": ms}

    def _headers(self) -> dict[str, str]:
        return {
            "Cookie": self.cookie,
            "Origin": "https://pan.quark.cn",
            "Referer": "https://pan.quark.cn/",
            "User-Agent": _UA,
            "Accept": "application/json, text/plain, */*",
        }

    @staticmethod
    def _explain_status(path: str, status: int) -> str:
        if status == 404:
            return (
                f"quark {path} -> HTTP 404: 该分享在夸克侧不存在(被删除/失效/资源下架)"
            )
        if status in (401, 403):
            return (
                f"quark {path} -> HTTP {status}: 夸克 cookie 过期或失效,"
                "需要重新从 pan.quark.cn 抓一份 cookie 替换 config.yaml 里的 quark_cookie"
            )
        if status == 429:
            return f"quark {path} -> HTTP 429: 被限流,稍后再试"
        return f"quark {path} -> HTTP {status}"

    async def _post(self, path: str, body: dict[str, Any]) -> dict:
        params = {**_COMMON_PARAMS, **self._now_params()}
        url = f"{_BASE}{path}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as c:
                r = await c.post(
                    url, params=params, json=body, headers=self._headers()
                )
                r.raise_for_status()
                j = r.json()
        except httpx.HTTPStatusError as exc:
            raise QuarkError(self._explain_status(path, exc.response.status_code)) from exc
        if j.get("code") not in (0, None):
            raise QuarkError(
                f"quark POST {path} failed: code={j.get('code')} "
                f"msg={j.get('message')} body={j}"
            )
        return j.get("data") or {}

    async def _get(self, path: str, params: dict[str, Any]) -> dict:
        full = {**_COMMON_PARAMS, **self._now_params(), **params}
        url = f"{_BASE}{path}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as c:
                r = await c.get(url, params=full, headers=self._headers())
                r.raise_for_status()
                j = r.json()
        except httpx.HTTPStatusError as exc:
            raise QuarkError(self._explain_status(path, exc.response.status_code)) from exc
        if j.get("code") not in (0, None):
            raise QuarkError(
                f"quark GET {path} failed: code={j.get('code')} "
                f"msg={j.get('message')} body={j}"
            )
        return j.get("data") or {}

    # --------------------------------------------------------------- share API

    async def get_share_token(self, pwd_id: str, passcode: str = "") -> str:
        """Resolve ``pwd_id`` (+ optional passcode) to a short-lived stoken."""
        data = await self._post(
            "/1/clouddrive/share/sharepage/token",
            {"pwd_id": pwd_id, "passcode": passcode or ""},
        )
        stoken = data.get("stoken")
        if not stoken:
            raise QuarkError(f"no stoken in token response for pwd_id={pwd_id}")
        return stoken

    async def list_share_root(
        self,
        pwd_id: str,
        stoken: str,
        *,
        pdir_fid: str = "0",
        page: int = 1,
        size: int = 50,
    ) -> list[QuarkFile]:
        """List items at ``pdir_fid`` inside the share (default: root)."""
        data = await self._get(
            "/1/clouddrive/share/sharepage/detail",
            {
                "pwd_id": pwd_id,
                "stoken": stoken,
                "pdir_fid": pdir_fid,
                "force": "0",
                "_page": page,
                "_size": size,
                "_sort": "file_type:asc,updated_at:desc",
                "_fetch_banner": "0",
                "_fetch_share": "0",
                "_fetch_total": "1",
            },
        )
        out: list[QuarkFile] = []
        for it in data.get("list") or []:
            out.append(QuarkFile(
                fid=it.get("fid") or "",
                name=it.get("file_name") or "",
                size=int(it.get("size") or 0),
                # In Quark, ``dir=True`` for folders; ``file_type`` is unreliable.
                is_dir=bool(it.get("dir") or it.get("file_type") == 0),
                share_fid_token=it.get("share_fid_token") or "",
            ))
        return out

    async def save_share(
        self,
        *,
        pwd_id: str,
        stoken: str,
        files: list[QuarkFile],
        to_pdir_fid: str = "0",
    ) -> str:
        """Kick off a "save share to my drive" task. Returns task_id (async)."""
        if not files:
            raise ValueError("no files to save")
        data = await self._post(
            "/1/clouddrive/share/sharepage/save",
            {
                "fid_list": [f.fid for f in files],
                "fid_token_list": [f.share_fid_token for f in files],
                "to_pdir_fid": to_pdir_fid,
                "pwd_id": pwd_id,
                "stoken": stoken,
                "pdir_fid": "0",
                "scene": "link",
            },
        )
        task_id = data.get("task_id")
        if not task_id:
            raise QuarkError(f"save_share returned no task_id: {data}")
        return task_id

    async def poll_task(self, task_id: str, *, retry_index: int = 0) -> dict:
        """Single poll of the task endpoint."""
        return await self._get(
            "/1/clouddrive/task",
            {"task_id": task_id, "retry_index": retry_index},
        )

    async def wait_task(
        self,
        task_id: str,
        *,
        timeout_s: float = 60.0,
        poll_interval_s: float = 1.5,
    ) -> dict:
        """Poll until the task succeeds, fails, or times out."""
        deadline = time.monotonic() + timeout_s
        i = 0
        while time.monotonic() < deadline:
            data = await self.poll_task(task_id, retry_index=i)
            status = data.get("status")
            # 0=pending  1=running  2=succeeded  3=failed
            if status == 2:
                return data
            if status == 3:
                raise QuarkError(f"quark task {task_id} failed: {data}")
            i += 1
            await asyncio.sleep(poll_interval_s)
        raise QuarkError(f"quark task {task_id} timed out after {timeout_s}s")

    # --------------------------------------------------------------- high-level

    async def transfer_share(
        self,
        share_url: str,
        passcode: str = "",
        *,
        timeout_s: float = 90.0,
    ) -> TransferResult:
        """End-to-end: take a share URL + passcode and save it to my drive.

        Returns the list of top-level file/folder names that were saved
        (which is what shows up in OpenList under ``/quark/来自：分享/``).
        """
        t0 = time.monotonic()
        pwd_id = extract_pwd_id(share_url)
        stoken = await self.get_share_token(pwd_id, passcode)

        files = await self.list_share_root(pwd_id, stoken)
        if not files:
            raise QuarkError(f"share {pwd_id} is empty / inaccessible")

        task_id = await self.save_share(
            pwd_id=pwd_id, stoken=stoken, files=files,
        )
        await self.wait_task(task_id, timeout_s=timeout_s)

        return TransferResult(
            saved_names=[f.name for f in files],
            task_id=task_id,
            duration_sec=time.monotonic() - t0,
        )


__all__ = [
    "QuarkClient", "QuarkFile", "QuarkError", "TransferResult", "extract_pwd_id",
]
