# -*- coding: utf-8 -*-
"""诊断 build 失败原因：复刻 build 路由逻辑，打印完整 BuildResult（含 spine_missing）"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app import db, projects as svc
from app.epub.build import build_epub

pid = sys.argv[1] if len(sys.argv) > 1 else "2eb63a0a"
pdir = svc.project_dir(pid)
conn = db.connect(pdir / "state.db", db.READONLY)
meta = db.get_all_meta(conn)
rows = conn.execute(
    "SELECT f.id AS file_id, f.path AS file_path, b.path bp, b.kind, b.text, b.translation, "
    "b.img_path, b.pos_y FROM blocks b JOIN files f ON f.id=b.file_id "
    "WHERE b.translation IS NOT NULL AND b.translation != '' "
    "AND b.status IN ('done','confirmed') ORDER BY b.file_id, b.seq"
).fetchall()
conn.close()

fmt = meta.get("fmt", "epub")
print("项目 %s | %s | fmt=%s | 已译块 %d" % (pid, meta.get("title"), fmt, len(rows)))

suffix = meta.get("tgt_lang", "zh-CN") == "en" and "（EN）" or "（译文）"
out_dir = pdir / "output"
out_dir.mkdir(exist_ok=True)
out = out_dir / f"{meta.get('title', 'book')}{suffix}.epub"

blocks_by_file = {}
for r in rows:
    blocks_by_file.setdefault(r["file_path"], []).append({
        "path": r["bp"], "kind": r["kind"], "text": r["text"],
        "translation": r["translation"], "img_path": r["img_path"] or "",
    })

res = build_epub(pdir / "book.epub", blocks_by_file,
                 target_lang=meta.get("tgt_lang", ""), current_lang=meta.get("src_lang", ""),
                 output_path=out, ncx_path=meta.get("ncx_path", ""))

d = res.as_dict()
print("\n=== BuildResult ===")
for k, v in d.items():
    if isinstance(v, list) and len(v) > 12:
        print("  %-16s (%d 项) 前 12:" % (k, len(v)))
        for x in v[:12]:
            print("       ", x)
    else:
        print("  %-16s %s" % (k, v))
