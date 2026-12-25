# -*- coding: utf-8 -*-
"""扫描译书所有项目，列出 PDF 类型及其翻译进度"""
import sqlite3, os, glob, sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

rows = []
for d in sorted(glob.glob(os.path.join("projects", "*"))):
    db = os.path.join(d, "state.db")
    if not os.path.isfile(db):
        continue
    pid = os.path.basename(d)
    try:
        c = sqlite3.connect(db)
        m = dict(c.execute("select key,value from meta"))
        tot = c.execute("select count(*) from blocks").fetchone()[0]
        done = c.execute("select count(*) from blocks where status='done'").fetchone()[0]
        # OCR 相关：image 块的 img_path 数量
        imgs = c.execute("select count(*) from blocks where img_path is not null and img_path<>''").fetchone()[0]
        c.close()
        rows.append({"fmt": m.get("fmt", "?"), "created": m.get("created", ""), "pid": pid,
                     "title": m.get("title", "?"), "tot": tot, "done": done,
                     "src": m.get("src_name", ""), "imgs": imgs,
                     "mtime": os.path.getmtime(db)})
    except Exception as e:
        rows.append({"fmt": "ERR", "created": "", "pid": pid, "title": str(e)[:40],
                     "tot": 0, "done": 0, "src": "", "imgs": 0, "mtime": 0})

pdfs = [r for r in rows if r["fmt"] == "pdf"]
print("总项目 %d，其中 PDF %d 个\n" % (len(rows), len(pdfs)))

print("=== 按 state.db 修改时间排序的 PDF 项目（前 15）===")
import time
for r in sorted(pdfs, key=lambda x: x["mtime"], reverse=True)[:15]:
    pct = (r["done"] * 100 // r["tot"]) if r["tot"] else 0
    print("  %s | %s | %-38s | 块 %5d/%-5d %3d%% | 图 %d | %s"
          % (r["pid"], time.strftime("%m-%d %H:%M", time.localtime(r["mtime"])),
             r["title"][:38], r["done"], r["tot"], pct, r["imgs"], r["src"][:30]))

print("\n=== 全部项目按修改时间前 12（任意格式）===")
for r in sorted(rows, key=lambda x: x["mtime"], reverse=True)[:12]:
    pct = (r["done"] * 100 // r["tot"]) if r["tot"] else 0
    print("  %s | %-4s | %s | %-38s | 块 %5d/%-5d %3d%%"
          % (r["pid"], r["fmt"], time.strftime("%m-%d %H:%M", time.localtime(r["mtime"])),
             r["title"][:38], r["done"], r["tot"], pct))
