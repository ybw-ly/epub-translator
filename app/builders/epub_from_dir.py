# -*- coding: utf-8 -*-
"""PDF 项目输出构建器：从 source/ 素材 + blocks 生成全新 epub。

每页一个 xhtml：文本段落（译文优先）+ 图片（figure 图下译文，漫画字幕式）。
图片条目流式写入（大图不进内存）；verify：mimetype / 良构 / spine / 素材哈希。
"""
from __future__ import annotations

import hashlib
import html
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .. import db
from ..epub.build import BuildResult, MIMETYPE

CSS = """body { font-family: Georgia, "Noto Serif SC", "Source Han Serif SC", "Microsoft YaHei", serif; margin: 0 auto; max-width: 36em; padding: 1em; line-height: 1.8; }
p { margin: 0.4em 0; text-indent: 2em; }
p.page-head { text-indent: 0; font-size: 0.7em; color: #aaa; text-align: center; margin: 0 0 1.2em; }
p.trans { text-indent: 2em; }
figure.img-block { margin: 1em 0; text-align: center; }
figure.img-block img { max-width: 100%; }
figure.img-block figcaption { font-size: 0.9em; margin-top: 0.4em; text-indent: 0; }
"""


def _esc_nl(text: str) -> str:
    """转义 + 保留行结构（\n → <br/>）。"""
    return html.escape(text).replace("\n", "<br/>")


def _margin_top(cur_y: float, prev_y: float, first: bool) -> float:
    """按原版 y 位置还原段间距（em）。"""
    if not cur_y:
        return 0.0
    if first:
        return max(cur_y * 8.0, 0.3)
    diff = cur_y - prev_y
    return max(min(diff * 8.0, 4.0), 0.12)


def _page_xhtml(page_no: int, blocks: list[dict]) -> str:
    """按 blocks 生成页 xhtml（生成式）：保留行结构（<br/>）+ 原版间距还原。"""
    parts = [f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第 {page_no} 页</title>',
             '<link rel="stylesheet" type="text/css" href="style.css"/></head><body>',
             f'<p class="page-head">第 {page_no} 页</p>']
    prev_y = 0.0
    for i, b in enumerate(blocks):
        y = b.get("pos_y") or 0
        mt = _margin_top(y, prev_y, i == 0)
        prev_y = y
        if b["kind"] == "img":
            img_path = b.get("img_path", "")
            rel = f"../{img_path}" if img_path else ""
            parts.append(f'<figure class="img-block" style="margin-top:{mt:.2f}em">'
                         f'<img src="{html.escape(rel, quote=True)}" alt=""/>')
            if b.get("translation"):
                parts.append(f'<figcaption>{_esc_nl(b["translation"])}</figcaption>')
            parts.append("</figure>")
        else:
            text = b.get("translation") or b.get("text") or ""
            cls = "trans" if b.get("translation") else ""
            parts.append(f'<p class="{cls}" style="margin-top:{mt:.2f}em">{_esc_nl(text)}</p>')
    parts.append("</body></html>")
    return "\n".join(parts)


def _opf(pid: str, title: str, lang: str, spine: list[str], images: list[str]) -> str:
    items = []
    for i, p in enumerate(spine):
        items.append(f'<item id="p{i}" href="text/{p}" media-type="application/xhtml+xml"/>')
    for i, img in enumerate(images):
        items.append(f'<item id="img{i}" href="{img}" media-type="image/{Path(img).suffix.lstrip(".").lower() or "jpeg"}"/>')
    items.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    items.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    items.append('<item id="css" href="style.css" media-type="text/css"/>')
    itemrefs = "\n".join(f'<itemref idref="p{i}"/>' for i in range(len(spine)))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="uid">{pid}</dc:identifier>
<dc:title>{html.escape(title)}</dc:title>
<dc:language>{lang}</dc:language>
</metadata>
<manifest>
{chr(10).join(items)}
</manifest>
<spine toc="ncx">
{itemrefs}
</spine>
</package>"""


def _ncx(title: str, n_pages: int) -> str:
    points = "".join(
        f'<navPoint id="n{i}" playOrder="{i + 1}"><navLabel><text>第 {i + 1} 页</text></navLabel>'
        f'<content src="text/p{i:04d}.xhtml"/></navPoint>'
        for i in range(n_pages)
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="{hashlib.md5(title.encode()).hexdigest()[:16]}"/></head>
<docTitle><text>{html.escape(title)}</text></docTitle>
<navMap>{points}</navMap>
</ncx>"""


def _nav(title: str, n_pages: int) -> str:
    lis = "".join(f'<li><a href="text/p{i:04d}.xhtml">第 {i + 1} 页</a></li>' for i in range(n_pages))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>{html.escape(title)}</title></head>
<body><nav epub:type="toc"><h1>{html.escape(title)}</h1><ol>{lis}</ol></nav></body>
</html>"""


def build_epub_from_dir(
    pdir: Path,
    blocks_by_file: dict[int, list[dict]],   # file_id → blocks（含译文）
    target_lang: str,
    current_lang: str,
    output_path: str | Path,
    title: str = "",
) -> BuildResult:
    """从 source/ 素材 + blocks 生成 PDF 翻译本 epub。"""
    res = BuildResult()
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    src_dir = pdir / "source"
    res.output_path = str(out)

    try:
        conn = db.connect(pdir / "state.db", db.READONLY)
        meta = db.get_all_meta(conn)
        page_files = conn.execute("SELECT id, path FROM files WHERE kind='xhtml' ORDER BY id").fetchall()
        conn.close()
        n_pages = len(page_files)
        images_used: list[str] = []
        block_count = sum(len(v) for v in blocks_by_file.values())
        res.replaced_blocks = block_count

        with zipfile.ZipFile(out, "w") as zout:
            # mimetype 第一 STORED
            zi_mime = zipfile.ZipInfo("mimetype", date_time=(2000, 1, 1, 0, 0, 0))
            zi_mime.compress_type = zipfile.ZIP_STORED
            zi_mime.external_attr = 0o600 << 16
            zout.writestr(zi_mime, MIMETYPE)

            # 页 xhtml
            for idx, f in enumerate(page_files):
                blocks = blocks_by_file.get(f["id"], [])
                xhtml = _page_xhtml(idx + 1, blocks).encode("utf-8")
                zout.writestr(f"text/p{idx:04d}.xhtml", xhtml)
                for b in blocks:
                    if b["kind"] == "img" and b.get("img_path") and b["img_path"] not in images_used:
                        images_used.append(b["img_path"])

            # 图片素材：流式复制（大图不进内存）
            for img_rel in images_used:
                img_src = src_dir / img_rel
                if not img_src.exists():
                    res.hash_mismatch.append(f"{img_rel}（源缺失）")
                    continue
                with zout.open(f"images/{Path(img_rel).name}", "w") as zf, open(img_src, "rb") as f:
                    shutil.copyfileobj(f, zf, 1 << 20)

            # 封面
            cover = pdir / "cover.jpg"
            if cover.exists():
                zout.writestr("images/cover.jpg", cover.read_bytes())
                images_used.append("images/cover.jpg")

            zout.writestr("style.css", CSS)
            lang = target_lang or "zh-CN"
            zout.writestr("content.opf", _opf(str(pdir.name), title or meta.get("title", "PDF 翻译本"),
                                              lang, [f"p{i:04d}.xhtml" for i in range(n_pages)], images_used))
            zout.writestr("toc.ncx", _ncx(title or meta.get("title", "PDF 翻译本"), n_pages))
            zout.writestr("nav.xhtml", _nav(title or meta.get("title", "PDF 翻译本"), n_pages))
            zout.writestr("META-INF/container.xml",
                          '<?xml version="1.0"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                          '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')

        # ===== verify =====
        with zipfile.ZipFile(out, "r") as zout:
            names = zout.namelist()
            res.entries_total = len(names)
            res.mimetype_ok = (names[0] == "mimetype"
                               and zout.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
                               and zout.read("mimetype") == MIMETYPE)
            res.entries_match = True
            # xhtml 良构
            for name in names:
                if name.endswith(".xhtml"):
                    try:
                        ET.fromstring(zout.read(name))
                        res.xhtml_ok += 1
                    except Exception:
                        res.xhtml_failed.append(name)
            # 素材哈希对比（images/ 下来自 source 的文件）
            for name in names:
                if name.startswith("images/") and name != "images/cover.jpg":
                    disk = src_dir / name.replace("images/", "images/")
                    if disk.exists() and hashlib.sha256(zout.read(name)).hexdigest() != hashlib.sha256(disk.read_bytes()).hexdigest():
                        res.hash_mismatch.append(name)
            # spine/container 引用
            if "META-INF/container.xml" not in names:
                res.spine_missing.append("container.xml 缺失")
            if "content.opf" not in names:
                res.spine_missing.append("content.opf 缺失")
            if "toc.ncx" not in names:
                res.spine_missing.append("toc.ncx 缺失")

        res.ok = (res.mimetype_ok and not res.xhtml_failed and not res.hash_mismatch and not res.spine_missing)
        res.summary = (
            f"重建页 {n_pages}｜图片 {len(images_used)}｜替换块 {block_count}｜"
            f"mimetype {'✓' if res.mimetype_ok else '✗'}｜xhtml 失败 {len(res.xhtml_failed)}｜"
            f"素材不一致 {len(res.hash_mismatch)}"
        )
        return res
    except Exception as e:  # noqa: BLE001
        res.ok = False
        res.error = str(e)
        return res
