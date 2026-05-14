"""Write Emby-friendly ``.strm`` files.

Directory layout (per spec Section 9)::

    {media_root}/
    └─ {series_name}/
       └─ Season {season:02d}/
          └─ {series_name} S{season:02d}E{episode:02d}.strm
"""
from __future__ import annotations

import re
from pathlib import Path

# Characters forbidden in Windows filenames. Also covered: control chars 0x00-0x1F.
_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

# Windows max path is 260 unless long-path mode is on. Truncate series name to
# keep us comfortably under that for nested folders.
_MAX_SERIES_LEN = 80


def sanitize(name: str) -> str:
    """Replace filesystem-illegal characters with ``_`` and trim length."""
    cleaned = _ILLEGAL.sub("_", name).strip()
    cleaned = cleaned.rstrip(".")
    cleaned = cleaned.replace("\u3000", " ")
    if len(cleaned) > _MAX_SERIES_LEN:
        cleaned = cleaned[:_MAX_SERIES_LEN].rstrip()
    return cleaned or "Unknown"


def write_strm(
    *,
    series_name: str,
    season: int,
    episode: int,
    episode_id: int,
    media_root: str | Path,
    proxy_url: str,
) -> Path:
    """Write a single-line ``.strm`` and return its absolute :class:`Path`.

    ``proxy_url`` should be the *base* URL of the proxy (no trailing slash);
    we append ``/play/{episode_id}``.
    """
    safe_series = sanitize(series_name)
    series_dir = Path(media_root) / safe_series / f"Season {season:02d}"
    series_dir.mkdir(parents=True, exist_ok=True)
    fname = f"{safe_series} S{season:02d}E{episode:02d}.strm"
    path = series_dir / fname
    proxy_url = proxy_url.rstrip("/")
    path.write_text(f"{proxy_url}/play/{episode_id}\n", encoding="utf-8")
    return path


__all__ = ["sanitize", "write_strm"]
