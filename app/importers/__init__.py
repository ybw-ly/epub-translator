# -*- coding: utf-8 -*-
"""导入器分发：按文件后缀选择 importer，统一返回项目信息 dict。"""
from __future__ import annotations

import shutil
from pathlib import Path

from ..config import PROJECTS_DIR
from ..epub.parse import EpubError
from ..projects import _now, get_project, project_dir, new_project_id

SUPPORTED = {".epub", ".pdf", ".azw3", ".mobi"}


def import_project(src_epub: str | Path) -> dict:
    """导入电子书建项目。失败抛 EpubError。"""
    src = Path(src_epub)
    if not src.exists():
        raise EpubError(f"文件不存在：{src}")
    ext = src.suffix.lower()
    if ext not in SUPPORTED:
        raise EpubError(f"暂不支持格式 {ext}（支持：{'/'.join(sorted(SUPPORTED))}）")

    pid = new_project_id()
    pdir = project_dir(pid)
    pdir.mkdir(parents=True, exist_ok=True)

    try:
        if ext == ".epub":
            from .epub_importer import import_epub
            import_epub(src, pdir)
        elif ext == ".pdf":
            from .pdf_importer import import_pdf
            import_pdf(src, pdir)
        elif ext in (".azw3", ".mobi"):
            from .azw3_importer import import_azw3
            import_azw3(src, pdir)
        return get_project(pid)
    except EpubError:
        shutil.rmtree(pdir, ignore_errors=True)
        raise
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(pdir, ignore_errors=True)
        if isinstance(e, EpubError):
            raise
        raise EpubError(f"导入失败：{e}") from e
