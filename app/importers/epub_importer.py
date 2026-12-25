# -*- coding: utf-8 -*-
"""EPUB/azw3 通用导入器：复制原件 → 解压 source/ → 解析结构 → 提取文字块入库。

_process_book 处理"已就位的 book.epub"（azw3 解包合成后复用此函数）。
"""
from __future__ import annotations

import hashlib
import shutil
import zipfile
from pathlib import Path

from .. import db
from ..epub import extract as X
from ..epub.parse import (EpubError, decode_bytes, detect_language,
                          entry_name_ok, guess_kind, is_xhtml, parse_epub)
from ..projects import _now


def import_epub(src: Path, pdir: Path) -> dict:
    """导入 epub。pdir 已创建。"""
    parsed = parse_epub(src)
    if parsed.encrypted:
        raise EpubError("该书包含 DRM 加密内容，暂不支持导入")
    try:
        book_copy = pdir / "book.epub"
        src_hash, book_size = _copy_book(src, book_copy)
        _process_book(
            book_copy, pdir,
            title=parsed.meta.title or Path(src).stem,
            src_name=src.name, src_hash=src_hash, book_size=book_size,
            fmt="epub", version=parsed.meta.version,
            language=parsed.meta.language,
            opf_path=parsed.meta.opf_path, ncx_path=parsed.meta.ncx_path,
            cover_path=parsed.meta.cover_path,
        )
        return {"meta": {"fmt": "epub"}, "n_blocks": 0, "n_files": 0}
    except Exception:
        shutil.rmtree(pdir, ignore_errors=True)
        raise


def _copy_book(src: Path, dst: Path) -> tuple[str, int]:
    sha = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while chunk := fin.read(1 << 20):
            sha.update(chunk)
            fout.write(chunk)
    return sha.hexdigest(), dst.stat().st_size


def _process_book(book_copy: Path, pdir: Path, title: str, src_name: str,
                  src_hash: str, book_size: int, fmt: str, version: str,
                  language: str = "", opf_path: str = "", ncx_path: str = "",
                  cover_path: str = "") -> None:
    """处理已就位的 book.epub：解压 → 封面 → 语言 → files/blocks 入库。"""
    # 2. 解压到 source/（防御 zip slip）
    src_dir = pdir / "source"
    src_dir.mkdir(exist_ok=True)
    with zipfile.ZipFile(book_copy, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            if not entry_name_ok(name):
                raise EpubError(f"条目名异常（可能为 GBK 老式 zip）：{name!r}")
            target = (src_dir / name).resolve()
            if not str(target).startswith(str(src_dir.resolve())):
                raise EpubError(f"非法条目路径：{name}")
            if name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as fin, open(target, "wb") as fout:
                shutil.copyfileobj(fin, fout, 1 << 20)

    # 3. 封面
    if cover_path:
        try:
            with zipfile.ZipFile(book_copy) as zf:
                data = zf.read(cover_path)
            ext = Path(cover_path).suffix.lower()
            if ext in (".jpg", ".jpeg"):
                (pdir / "cover.jpg").write_bytes(data)
            elif ext == ".png":
                from PIL import Image
                import io as _io
                Image.open(_io.BytesIO(data)).convert("RGB").save(pdir / "cover.jpg", "JPEG", quality=88)
        except Exception:
            pass

    # 4. 语言方向
    from bs4 import BeautifulSoup
    parts = []
    with zipfile.ZipFile(book_copy) as zf:
        for name in (spine_files(book_copy)[:3]):
            if not is_xhtml(name):
                continue
            try:
                soup = BeautifulSoup(decode_bytes(zf.read(name))[0], "html.parser")
                parts.append(X.normalize_text(X._text_with_br(soup.body or soup)))
            except Exception:
                continue
    sample = " ".join(parts)[:8000]
    src_lang, suggest_tgt = detect_language(sample)
    if language and language.startswith("zh"):
        src_lang = "zh"
    if language and language.startswith("en"):
        src_lang = "en"

    # 5. 建库
    state = pdir / "state.db"
    db.init_db(state)
    conn = db.connect(state)
    meta = {
        "fmt": fmt,
        "title": title,
        "src_name": src_name,
        "src_hash": src_hash,
        "book_size": book_size,
        "version": version,
        "src_lang": src_lang,
        "tgt_lang": suggest_tgt,
        "created": _now(),
        "opf_path": opf_path,
        "ncx_path": ncx_path,
    }
    for k, v in meta.items():
        db.set_meta(conn, k, v)

    # 6. files + blocks（含 v2 img 块：插图与纯图片页）
    with zipfile.ZipFile(book_copy) as zf:
        for info in zf.infolist():
            name = info.filename
            if name.endswith("/"):
                continue
            kind = guess_kind(name)
            if kind != "xhtml":
                conn.execute(
                    "INSERT INTO files(path,kind,size,status) VALUES(?,?,?, 'ok')",
                    (name, kind, info.file_size),
                )
                continue
            try:
                raw = zf.read(name)
                blocks = X.extract_blocks(raw)
                blocks.extend(X.collect_img_blocks(raw))
            except Exception as e:  # noqa: BLE001
                conn.execute(
                    "INSERT INTO files(path,kind,size,status,error) VALUES(?,?,?,'error',?)",
                    (name, kind, info.file_size, str(e)[:500]),
                )
                continue
            cur = conn.execute(
                "INSERT INTO files(path,kind,size,status,block_count) VALUES(?,?,?,'ok',?)",
                (name, kind, info.file_size, len(blocks)),
            )
            fid = cur.lastrowid
            for i, b in enumerate(blocks):
                conn.execute(
                    "INSERT INTO blocks(file_id,path,kind,tag,text,text_hash,seq,img_path,page_no) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (fid, b["path"], b["kind"], b.get("tag", "p"), b["text"],
                     b.get("text_hash", ""), i, b.get("img_path", ""), b.get("page_no", 0)),
                )
    conn.commit()
    conn.execute("UPDATE files SET status='empty' WHERE kind='xhtml' AND block_count=0")
    conn.commit()
    conn.close()


def spine_files(book_copy: Path) -> list[str]:
    """spine 阅读顺序文件列表（供语言检测）。"""
    parsed = parse_epub(book_copy)
    return parsed.meta.spine
