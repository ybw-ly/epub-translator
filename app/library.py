# -*- coding: utf-8 -*-
"""书库扫描与缓存：多目录遍历 + 快照缓存（开机只扫一次，TTL 内秒回）。"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .config import DATA_DIR, get_settings

CACHE_FILE = DATA_DIR / "library_cache.json"
TTL = 300        # 秒：缓存有效期
EXTS = (".epub", ".pdf", ".azw3", ".mobi")

_lock = threading.Lock()
_cache: dict | None = None


def library_dirs() -> list[Path]:
    """书库目录列表（library_dirs 优先，兼容旧 library_dir 单值）。"""
    s = get_settings()
    dirs = s.get("library_dirs") or []
    if not dirs and s.get("library_dir"):
        dirs = [s["library_dir"]]
    return [Path(d) for d in dirs if d]


def scan_now() -> dict:
    """全量扫描书库（rglob 电子书文件列表）。"""
    files = []
    for base in library_dirs():
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and p.suffix.lower() in EXTS:
                try:
                    files.append({"path": str(p), "name": p.name,
                                  "size": p.stat().st_size})
                except OSError:
                    continue
    return {"ts": time.time(), "files": files}


def _load_file_cache() -> dict | None:
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("files"), list):
            return data
    except Exception:
        pass
    return None


def get_files(force: bool = False) -> dict:
    """返回书库文件缓存：TTL 内复用；过期/强制/无缓存 → 重扫并落盘。"""
    global _cache
    with _lock:
        now = time.time()
        if _cache is None:
            _cache = _load_file_cache()
        if not force and _cache and now - _cache.get("ts", 0) < TTL:
            return _cache
        _cache = scan_now()
        try:
            CACHE_FILE.write_text(json.dumps(_cache, ensure_ascii=False),
                                  encoding="utf-8")
        except Exception:
            pass
        return _cache


def refresh_background():
    """后台预扫（lifespan 调用，开机只扫一次，不阻塞启动）。"""
    try:
        get_files(force=True)
    except Exception:
        pass


def invalidate():
    """设置变更（书库目录等）时清空内存缓存并删磁盘缓存，下次请求重扫。"""
    global _cache
    with _lock:
        _cache = None
        try:
            CACHE_FILE.unlink(missing_ok=True)
        except Exception:
            pass
