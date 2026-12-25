# -*- coding: utf-8 -*-
"""azw3/mobi 导入器：KindleUnpack 解包 → mobi8 合成标准 epub zip → 复用 epub 管线。

原件存 book.azw3；解包产物（含 content.opf/spine/图片）合成为 book.epub。
KindleUnpack 固定于 vendor/KindleUnpack-master（commit bf0ca6e，2026-05-21）。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from ..config import BASE_DIR
from ..epub.parse import EpubError
from .epub_importer import _copy_book, _process_book

KINDLEUNPACK_DIR = BASE_DIR / "vendor" / "KindleUnpack-master"


def _strip_zakh(data: bytes) -> bytes:
    """剥离 ZAKH 容器头（新版 Kindle azw3：前 60 字节被替换，0x3C 起为标准 mobi 头）。

    重建 PalmDB 头前 0x3C 字节（压缩=0、名字、其余 0），返回标准 PalmDB 文件。
    非 ZAKH 文件原样返回。
    """
    if data[:4] == b"CR!Z" and data[60:68] == b"BOOKMOBI":
        head = bytearray(60)
        head[0] = 0x00
        name = b"book"
        head[4:4 + len(name)] = name
        return bytes(head) + data[60:]
    return data


def _unpack(azw3_path: Path, out_dir: Path):
    """subprocess 调 KindleUnpack 解包。失败抛 EpubError。"""
    if not KINDLEUNPACK_DIR.exists():
        raise EpubError(f"KindleUnpack 未找到（{KINDLEUNPACK_DIR}），请检查 vendor/ 目录")
    script = KINDLEUNPACK_DIR / "lib" / "kindleunpack.py"
    work = azw3_path
    # ZAKH 容器（新版 Kindle 下载的 azw3）→ 剥离为标准 PalmDB
    raw = azw3_path.read_bytes()
    stripped = _strip_zakh(raw)
    if stripped is not raw:
        work = azw3_path.with_suffix(".palm.mobi")
        work.write_bytes(stripped)
    # 注意：-d 是 DUMP 标志；输出目录是位置参数
    cmd = [sys.executable, str(script), "-s", str(work), str(out_dir)]
    # PYTHONIOENCODING：KindleUnpack banner 含 ©，GBK 控制台会崩
    env = {**__import__("os").environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=180,
                              cwd=str(KINDLEUNPACK_DIR), env=env)
    except subprocess.TimeoutExpired:
        raise EpubError("KindleUnpack 解包超时（180s）")
    except OSError as e:
        raise EpubError(f"KindleUnpack 运行失败：{e}")
    stderr = (proc.stderr or b"").decode("utf-8", "replace")
    if proc.returncode != 0:
        if "DRM" in stderr or "encrypted" in stderr.lower():
            raise EpubError("该书受 DRM 加密保护，KindleUnpack 无法解包")
        raise EpubError(f"KindleUnpack 解包失败（exit {proc.returncode}）：{stderr[:300]}")


def _build_standard_epub(mobi8_dir: Path, out_epub: Path) -> tuple[str, str]:
    """把 mobi8 解包目录合成为标准 epub zip（补 mimetype + container.xml）。

    返回 (opf_path, ncx_path)（zip 条目路径）。
    """
    entries = sorted(mobi8_dir.rglob("*"))
    files = [p for p in entries if p.is_file()]
    # 找 opf / ncx（相对 mobi8_dir 的 posix 路径）
    opf_path = ncx_path = ""
    for p in files:
        rel = p.relative_to(mobi8_dir).as_posix()
        if p.suffix.lower() == ".opf" and not opf_path:
            opf_path = rel
        elif p.suffix.lower() == ".ncx" and not ncx_path:
            ncx_path = rel

    rel_paths = {p.relative_to(mobi8_dir).as_posix(): p for p in files}
    with zipfile.ZipFile(out_epub, "w") as z:
        has_mimetype = "mimetype" in rel_paths
        if not has_mimetype:
            zi = zipfile.ZipInfo("mimetype", date_time=(2000, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o600 << 16
            z.writestr(zi, b"application/epub+zip")
        for rel, p in rel_paths.items():
            if rel == "mimetype" and has_mimetype:
                continue  # 已有则保持原样（逐条复制）
            z.write(p, rel)
        if "META-INF/container.xml" not in rel_paths:
            z.writestr("META-INF/container.xml",
                       '<?xml version="1.0"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                       '<rootfiles><rootfile full-path="%s" media-type="application/oebps-package+xml"/></rootfiles></container>'
                       % (opf_path or "content.opf"))
    if not opf_path:
        raise EpubError("解包产物中未找到 content.opf（可能为 mobi7 旧格式）")
    return opf_path, ncx_path


def import_azw3(src: Path, pdir: Path) -> dict:
    """导入 azw3/mobi。pdir 已创建。KindleUnpack 会判断 KF8/mobi7。"""
    # 1. 原件副本
    book_azw3 = pdir / "book.azw3"
    src_hash, book_size = _copy_book(src, book_azw3)

    # 2. 解包
    unpack_dir = pdir / "_unpack"
    unpack_dir.mkdir(exist_ok=True)
    try:
        _unpack(book_azw3, unpack_dir)
    except Exception:
        shutil.rmtree(pdir, ignore_errors=True)
        raise

    # 3. 找 mobi8 产物
    mobi8_dir = unpack_dir / "mobi8"
    if not mobi8_dir.exists():
        mobi7_dir = unpack_dir / "mobi7"
        if mobi7_dir.exists():
            shutil.rmtree(pdir, ignore_errors=True)
            raise EpubError("该书为旧 mobi7 格式（仅支持 KF8/azw3），请先转换格式")
        shutil.rmtree(pdir, ignore_errors=True)
        raise EpubError("KindleUnpack 未产出 mobi8 目录")

    # 4. 合成为标准 epub zip
    try:
        book_epub = pdir / "book.epub"
        opf_path, ncx_path = _build_standard_epub(mobi8_dir, book_epub)
    except Exception as e:
        shutil.rmtree(pdir, ignore_errors=True)
        raise EpubError(f"解包产物合成失败：{e}") from e

    # 5. 复用 epub 处理管线（解压 source/、提取块入库）
    try:
        _process_book(
            book_epub, pdir,
            title=Path(src).stem, src_name=src.name, src_hash=src_hash,
            book_size=book_size, fmt="azw3", version="azw3",
            opf_path=opf_path, ncx_path=ncx_path,
        )
    except Exception:
        shutil.rmtree(pdir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(unpack_dir, ignore_errors=True)
    return {"meta": {"fmt": "azw3"}, "n_blocks": 0, "n_files": 0}
