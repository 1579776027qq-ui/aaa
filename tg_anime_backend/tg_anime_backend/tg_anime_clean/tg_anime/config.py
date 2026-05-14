"""Config loading.

Reads ``config.yaml`` from (in order):
1. ``$TG_ANIME_CONFIG`` env var, if set
2. ``./config.yaml`` (cwd)
3. ``<package_root>/../config.yaml``

The returned object is a small attribute-access wrapper around the parsed
dict so that callers can write ``cfg.proxy.port`` instead of
``cfg["proxy"]["port"]`` (the spec uses dotted access throughout).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml


class _AttrDict(dict):
    """Dict that also exposes its keys as attributes (recursively)."""

    def __init__(self, data: dict[str, Any] | None = None):
        super().__init__()
        if data:
            for k, v in data.items():
                self[k] = self._wrap(v)

    @classmethod
    def _wrap(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return cls(value)
        if isinstance(value, list):
            return [cls._wrap(v) for v in value]
        return value

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


def _candidate_paths(explicit: str | os.PathLike[str] | None) -> list[Path]:
    paths: list[Path] = []
    if explicit:
        paths.append(Path(explicit))
    env = os.environ.get("TG_ANIME_CONFIG")
    if env:
        paths.append(Path(env))
    paths.append(Path.cwd() / "config.yaml")
    paths.append(Path(__file__).resolve().parent.parent / "config.yaml")
    return paths


def load_config(path: str | os.PathLike[str] | None = None) -> _AttrDict:
    """Load ``config.yaml`` and return a dotted-access wrapper.

    Also derives ``cfg.paths.db_path`` (= ``{data_dir}/anime.db``) for
    convenience so callers don't have to assemble it themselves.
    """
    for p in _candidate_paths(path):
        if p.is_file():
            with p.open("r", encoding="utf-8") as fh:
                raw = yaml.safe_load(fh) or {}
            cfg = _AttrDict(raw)
            # Derived: data_dir/anime.db
            data_dir = Path(cfg.paths.data_dir)
            cfg.paths.db_path = str(data_dir / "anime.db")
            cfg.paths.media_root = str(Path(cfg.paths.media_root))
            cfg.paths.log_dir = str(Path(cfg.paths.log_dir))
            return cfg
    raise FileNotFoundError(
        "config.yaml not found. Tried: "
        + ", ".join(str(p) for p in _candidate_paths(path))
    )
