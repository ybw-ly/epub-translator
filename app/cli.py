# -*- coding: utf-8 -*-
"""调试 CLI：python -m app.cli import|parse|build|blocks|verify <arg>

用法：
  python -m app.cli parse  <epub路径>       # 解析结构
  python -m app.cli import <epub路径>       # 导入建项目（解析+解压+提取块）
  python -m app.cli build  <项目id> [目标语言]  # 合成翻译本（无翻译=无损验证）
  python -m app.cli blocks <项目id> [file_id]  # 列出块（含译文）
  python -m app.cli verify <epub路径>       # 只解析验证结构完整性
  python -m app.cli projects                # 列出项目
"""
from __future__ import annotations

import json
import sys

from . import db, projects
from .config import PROJECTS_DIR


def cmd_parse(path: str):
    from .epub.parse import parse_epub
    parsed = parse_epub(path)
    m = parsed.meta
    print(f"标题: {m.title}")
    print(f"语言: {m.language}  版本: EPUB{m.version}")
    print(f"OPF:  {m.opf_path}")
    print(f"NCX:  {m.ncx_path or '-'}  nav: {m.nav_path or '-'}")
    print(f"封面: {m.cover_path or '-'}")
    print(f"spine: {len(m.spine)} 个文件")
    for s in m.spine[:12]:
        print(f"   - {s}")
    if len(m.spine) > 12:
        print(f"   ... 共 {len(m.spine)}")
    print(f"条目总数: {len(parsed.entries)}")
    print(f"加密条目: {parsed.encrypted or '无'}")


def cmd_import(path: str):
    info = projects.create_project(path)
    print(f"✅ 项目 {info['id']} 创建成功")
    print(f"   标题: {info['meta'].get('title')}")
    print(f"   方向: {info['meta'].get('src_lang')} → {info['meta'].get('tgt_lang')}")
    print(f"   块数: {info['stats']['n_blocks']}  文件数: {len(info['files'])}")
    print(f"   原件: {info['dirs']['book']}")
    print(f"   素材: {info['dirs']['source']}")
    if info["stats"]["n_blocks"] == 0:
        print("⚠ 无文字块（图片型书）")


def cmd_blocks(pid: str, file_id: str = ""):
    from .projects import get_project
    info = get_project(pid)
    conn = db.connect(projects.project_dir(pid) / "state.db", db.READONLY)
    sql = "SELECT id,file_id,path,kind,tag,status,text,translation FROM blocks"
    args = []
    if file_id:
        sql += " WHERE file_id=?"
        args.append(int(file_id))
    sql += " ORDER BY file_id, seq LIMIT 200"
    for r in conn.execute(sql, args):
        print(f"[{r['id']}] f{r['file_id']} {r['status']:10s} {r['kind']:4s} {r['path']}")
        print(f"      原: {r['text'][:100]}")
        if r["translation"]:
            print(f"      译: {r['translation'][:100]}")
    conn.close()


def cmd_build(pid: str, tgt_lang: str = ""):
    from .epub.build import build_epub
    pdir = projects.project_dir(pid)
    if not pdir.exists():
        print(f"❌ 项目不存在：{pid}")
        sys.exit(1)
    conn = db.connect(pdir / "state.db", db.READONLY)
    meta = db.get_all_meta(conn)
    rows = conn.execute(
        "SELECT f.path, b.path bp, b.kind, b.text, b.translation "
        "FROM blocks b JOIN files f ON f.id=b.file_id "
        "WHERE b.translation IS NOT NULL AND b.translation != '' "
        "AND b.status IN ('done','confirmed') ORDER BY b.file_id, b.seq"
    ).fetchall()
    conn.close()
    blocks_by_file: dict[str, list[dict]] = {}
    for r in rows:
        blocks_by_file.setdefault(r["path"], []).append({
            "path": r["bp"], "kind": r["kind"], "text": r["text"], "translation": r["translation"],
        })
    out = pdir / "output" / f"{meta.get('title','book')}（译文）.epub"
    res = build_epub(
        pdir / "book.epub", blocks_by_file,
        target_lang=tgt_lang or meta.get("tgt_lang", ""),
        current_lang=meta.get("src_lang", ""),
        output_path=out, ncx_path=meta.get("ncx_path", ""),
    )
    print(json.dumps(res.as_dict(), ensure_ascii=False, indent=2))
    print("✅ 合成成功" if res.ok else "❌ 合成未通过")
    sys.exit(0 if res.ok else 1)


def cmd_projects():
    for p in projects.list_projects():
        print(f"{p['id']}  {p['title'][:50]:52s} {p['src_lang']}→{p['tgt_lang']}  "
              f"块 {p['n_blocks']} 已译 {p['n_done']} 失败 {p['n_failed']}")


def _setup_io():
    """Windows 控制台 UTF-8 输出（防 GBK 编码崩溃）。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def cmd_reflow(pid: str):
    """对存量 PDF 项目重新提取 pos_y（排版重排用），不动 text/translation。

    打开 book.pdf 按 page_no + seq 顺序对应提取每块的 y 位置。
    """
    from app import db as _db
    from app.config import PROJECTS_DIR as _PDIR
    from app.importers import pdf_importer as P

    pdir = _PDIR / pid
    if not pdir.exists():
        print(f"❌ 项目不存在：{pid}")
        sys.exit(1)
    book = pdir / "book.pdf"
    if not book.exists():
        print("❌ 不是 PDF 项目（无 book.pdf）")
        sys.exit(1)
    import fitz
    doc = fitz.open(str(book))
    conn = _db.connect(pdir / "state.db")
    _db.migrate_db(conn)
    conn.commit()
    # 每个页文件的块按 seq 顺序取（elem/img 混合，y 由导入算法重新计算）
    rows = conn.execute(
        "SELECT f.id AS fid, b.id AS bid, b.page_no, b.seq, b.kind FROM blocks b "
        "JOIN files f ON f.id=b.file_id ORDER BY f.id, b.seq"
    ).fetchall()
    # 按页分组
    from collections import defaultdict
    by_page = defaultdict(list)
    for r in rows:
        by_page[r["page_no"]].append(r)
    updated = 0
    for pno, blks in by_page.items():
        if pno >= doc.page_count:
            continue
        page = doc[pno]
        page_h = page.rect.height
        try:
            d = page.get_text("dict")
        except Exception:
            d = {"blocks": []}
        lines = []
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            for ln in b.get("lines", []):
                spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                lines.append({"bbox": ln["bbox"], "spans": spans})
        full_text = "".join(s.get("text", "") for ln in lines for s in ln["spans"])
        if len(full_text.strip()) < P.MIN_TEXT_CHARS:
            # 图片页：无文本块 y；img 块用渲染位置（跳过，保持 0）
            continue
        paras = P._merge_lines_to_paragraphs(lines)
        para_y = P._merge_para_y(lines)
        # 按 seq 顺序映射：elem 块顺序对应 paras 顺序（与导入逻辑一致）
        elem_idx = 0
        for blk in blks:
            if blk["kind"] == "img":
                continue
            if elem_idx < len(para_y):
                y = round(para_y[elem_idx] / page_h, 4)
                conn.execute("UPDATE blocks SET pos_y=? WHERE id=?", (y, blk["bid"]))
                updated += 1
            elem_idx += 1
    conn.commit()
    conn.close()
    doc.close()
    print(f"✅ 已更新 {updated} 个块的 pos_y（重新合成即可生效）")


def asyncio_run_ocr(pid: str):
    """OCR 识别（同步 CLI 版）。"""
    import asyncio
    from .vision.client import OllamaClient, OllamaDownError
    from .vision.runner import ocr_project

    async def run():
        client = OllamaClient()
        try:
            health = await client.health()
            if not health.get("ok"):
                print(f"❌ Ollama 异常：{health.get('error')}")
                return
            if not health.get("model_ready"):
                print(f"❌ 模型 {client.model} 未安装（可用：{', '.join(health.get('models', []) or [])}）")
                return
        except OllamaDownError as e:
            print(f"❌ {e}")
            return
        finally:
            await client.close()
        print(f"开始识别（{client.model}，Ctrl+C 暂停）…")
        res = await ocr_project(pid, asyncio.Event())
        print(f"完成：{res}")

    asyncio.run(run())


def main():
    _setup_io()
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "parse" and len(sys.argv) >= 3:
        cmd_parse(sys.argv[2])
    elif cmd == "import" and len(sys.argv) >= 3:
        cmd_import(sys.argv[2])
    elif cmd == "build" and len(sys.argv) >= 3:
        cmd_build(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    elif cmd == "blocks" and len(sys.argv) >= 3:
        cmd_blocks(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    elif cmd == "projects":
        cmd_projects()
    elif cmd == "ocr" and len(sys.argv) >= 3:
        asyncio_run_ocr(sys.argv[2])
    elif cmd == "reflow" and len(sys.argv) >= 3:
        cmd_reflow(sys.argv[2])
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
