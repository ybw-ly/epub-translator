# -*- coding: utf-8 -*-
"""无目录书籍流水线：导入目录制作软件 → AI 生成目录 → 合成带目录的电子书到书库。

用法：python tools/import_navless.py [--scan FILE] [--limit N] [--skip-import] [--skip-generate]
- 默认读取 tools/navless_books.json 的 books 列表
- 每本：检查已导入 → 导入 → 串行 AI 生成（nav 表）→ 合成成品到 <DRIVE>/02-Books/电子书
  - PDF：fitz set_toc 写入书签（无损，阅读器侧边栏可导航）
  - EPUB：重组 zip 加 toc.ncx + nav.xhtml + OPF 引用
- 断点续跑：已存在成品文件的跳过
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from app import db, projects as svc  # noqa: E402
from app.config import PROJECTS_DIR  # noqa: E402

OUT_DIR = Path("<DRIVE>/02-Books/电子书")


def exported_path(book: dict) -> Path:
    """成品路径：<DRIVE>/02-Books/电子书/<原名>（带目录的电子书）。"""
    return OUT_DIR / book["name"]


def compose_book(pid: str, book: dict) -> tuple[bool, str]:
    """合成成品：nav 表 → 嵌入原电子书（PDF 书签 / EPUB NCX+nav）。

    返回 (ok, 描述)。
    """
    conn = db.connect(PROJECTS_DIR / pid / "state.db", db.READONLY)
    rows = conn.execute(
        "SELECT id, parent_id, level, title, page_no, file_id FROM nav ORDER BY id"
    ).fetchall()
    conn.close()
    if not rows:
        return False, "nav 为空，无法合成"
    src = Path(book["path"])
    ext = src.suffix.lower()
    out = exported_path(book)
    out.parent.mkdir(parents=True, exist_ok=True)

    if ext == ".pdf":
        import fitz
        doc = fitz.open(str(src))
        try:
            pages = doc.page_count
            valid = [e for e in rows if 0 <= int(e["page_no"] or 0) < pages]
            if not valid:
                return False, "目录条目无有效页码，未合成"
            # PDF 书签要求首级 = 1 且层级连续 → 归一化（最低级 → 1）
            min_lv = min(int(e["level"] or 3) for e in valid)
            toc = []
            prev_lv = 0
            for e in valid:
                lv = max(int(e["level"] or 3) - min_lv + 1, 1)
                if lv > prev_lv + 1:
                    lv = prev_lv + 1          # 防跳级（PyMuPDF 要求连续）
                prev_lv = lv
                toc.append([lv, e["title"] or "",
                            min(max(int(e["page_no"] or 0) + 1, 1), pages)])
            doc.set_toc(toc)
            doc.save(str(out), garbage=3, deflate=True)
        finally:
            doc.close()
        return True, f"PDF 书签 {len(toc)} 条 → {out.name}"

    if ext == ".epub":
        import html as _html
        import zipfile
        # 文件映射（file_id → 包内路径，目录 href 用）
        conn2 = db.connect(PROJECTS_DIR / pid / "state.db", db.READONLY)
        fid_path = {r["id"]: r["path"] for r in
                    conn2.execute("SELECT id, path FROM files").fetchall()}
        conn2.close()
        # 树构建（nav 表 parent_id 已是树）
        by_parent: dict[int, list] = {}
        for e in rows:
            by_parent.setdefault(e["parent_id"], []).append(e)
        # toc.ncx
        def ncx_items(parent: int, play: list) -> str:
            out_parts = []
            for e in by_parent.get(parent, []):
                play[0] += 1
                inner, play[0] = ncx_items(e["id"], play)
                href = fid_path.get(e["file_id"] or 0, "")
                out_parts.append(
                    f'<navPoint id="t{play[0]}" playOrder="{play[0]}">'
                    f'<navLabel><text>{_html.escape(e["title"] or "")}</text></navLabel>'
                    f'<content src="{_html.escape(href, quote=True)}"/>{inner}</navPoint>')
            return "".join(out_parts)
        # nav.xhtml
        def nav_items(parent: int) -> str:
            items = by_parent.get(parent, [])
            if not items:
                return ""
            lis = []
            for e in items:
                href = fid_path.get(e["file_id"] or 0, "")
                label = _html.escape(e["title"] or "")
                li = (f'<li><a href="{_html.escape(href, quote=True)}">{label}</a>'
                      f'{nav_items(e["id"])}</li>') if href else \
                     f"<li><span>{label}</span>{nav_items(e['id'])}</li>"
                lis.append(li)
            return "<ol>" + "".join(lis) + "</ol>"
        ncx = (f'<?xml version="1.0" encoding="utf-8"?>\n'
               f'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
               f'<head><meta name="dtb:uid" content="{pid}"/></head>'
               f'<docTitle><text>{_html.escape(book["name"])}</text></docTitle>'
               f'<navMap>{ncx_items(0, [0])}</navMap></ncx>')
        nav = (f'<?xml version="1.0" encoding="utf-8"?>\n'
               f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
               f'<head><title>目录</title></head>'
               f'<body><nav epub:type="toc"><h1>目录</h1>{nav_items(0)}</nav></body></html>')
        # zip 重组：复制原条目 + 插入 toc.ncx/nav.xhtml + 改 OPF
        import shutil
        tmp_out = out.with_suffix(".tmp.epub")
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(tmp_out, "w") as zout:
            for info in zin.infolist():
                zout.writestr(info, zin.read(info.filename))
            zout.writestr("toc.ncx", ncx)
            zout.writestr("nav.xhtml", nav)
            # OPF：manifest 补 item + spine 加 toc
            opf_names = [n for n in zin.namelist() if n.lower().endswith(".opf")]
            if opf_names:
                opf = zin.read(opf_names[0]).decode("utf-8", "replace")
                if 'id="ncx"' not in opf:
                    opf = opf.replace("</manifest>",
                                      '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>\n</manifest>')
                if 'id="nav"' not in opf:
                    opf = opf.replace("</manifest>",
                                      '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>\n</manifest>')
                if "<spine" in opf and 'toc="ncx"' not in opf:
                    opf = opf.replace("<spine", '<spine toc="ncx"', 1)
                zout.writestr(opf_names[0], opf.encode("utf-8"))
        tmp_out.replace(out)
        return True, f"EPUB 目录 {len(rows)} 条 → {out.name}"
    return False, f"不支持的格式：{ext}"


def already_imported(book: dict) -> str | None:
    """按 src_name + 大小匹配现有项目（防重名误判），返回 pid 或 None。"""
    for p in svc.list_projects():
        if p.get("src_name") == book["name"] and int(p.get("book_size") or 0) == int(book.get("size") or 0):
            return p["id"]
    return None


def process(book: dict, skip_import: bool, skip_generate: bool) -> str:
    """处理一本：返回状态字符串。"""
    name = book["name"]
    out = exported_path(book)
    if out.exists():
        return f"[跳过-已合成] {name}"
    pid = already_imported(book)
    if pid and not skip_import:
        return f"[跳过-已导入] {name} (pid={pid})"
    if not pid:
        if skip_import:
            return f"[跳过-未导入] {name}"
        try:
            info = svc.create_project(book["path"])
            pid = info["id"]
            print(f"  ✓ 已导入 {name} → {pid}", flush=True)
        except Exception as e:  # noqa: BLE001
            return f"[导入失败] {name}: {e}"
    if skip_generate:
        return f"[已导入-未生成] {name} (pid={pid})"
    # AI 生成（串行，Ollama 单卡）
    import asyncio
    from app.navgen import generate_nav
    try:
        res = asyncio.run(generate_nav(pid, asyncio.Event()))
    except Exception as e:  # noqa: BLE001
        return f"[生成失败] {name}: {e}"
    n = res.get("n_headings", 0)
    if not n:
        return f"[无标题-跳过] {name}（AI 未找到标题，未合成）"
    ok, desc = compose_book(pid, book)
    if not ok:
        return f"[合成失败] {name}: {desc}"
    return f"✓ {name}: AI 目录 {n} 条 → {desc}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", default=str(BASE / "tools" / "navless_books.json"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--skip-import", action="store_true")
    ap.add_argument("--skip-generate", action="store_true")
    ap.add_argument("--only", default="", help="只处理文件名包含该串的书")
    args = ap.parse_args()

    data = json.loads(Path(args.scan).read_text(encoding="utf-8"))
    books = data["books"]
    # 特殊格式排除：azw3（zipfile 探测误判，实际多为 Kindle 专有格式）与 mobi7（导入器不支持）
    books = [b for b in books if b["ext"] not in (".azw3", ".mobi")]
    if args.only:
        books = [b for b in books if args.only in b["name"]]
    if args.limit:
        books = books[: args.limit]
    print(f"待处理 {len(books)} 本（共扫描 {data['scanned']}，无目录 {len(books) if not args.limit else '...'}）")

    stats = {"ok": 0, "skip": 0, "fail": 0}
    for i, b in enumerate(books, 1):
        print(f"[{i}/{len(books)}] {b['name']}", flush=True)
        st = process(b, args.skip_import, args.skip_generate)
        print(f"  {st}", flush=True)
        if st.startswith("✓"):
            stats["ok"] += 1
        elif st.startswith("[跳过"):
            stats["skip"] += 1
        else:
            stats["fail"] += 1
        if i % 10 == 0:
            print(f"  -- 进度 {i}/{len(books)}: 成功 {stats['ok']} 跳过 {stats['skip']} 失败 {stats['fail']}", flush=True)
    print(f"全部完成: 成功 {stats['ok']} 跳过 {stats['skip']} 失败 {stats['fail']}")


if __name__ == "__main__":
    main()
