# -*- coding: utf-8 -*-
"""扫描书库：找出没有目录导航结构的电子书（epub/azw3/mobi 查 NCX/nav，PDF 查 outline）。

输出：无目录清单 JSON（tools/navless_books.json）+ 统计。
"""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOTS = ["<DRIVE>/02-Books/电子书", "<DRIVE>/看书"]
OUT = Path(__file__).resolve().parent / "navless_books.json"
EXTS = (".epub", ".pdf", ".azw3", ".mobi")


def has_nav(path: Path) -> bool:
    ext = path.suffix.lower()
    if ext in (".epub", ".azw3", ".mobi"):
        try:
            with zipfile.ZipFile(path) as z:
                names = [n.lower() for n in z.namelist()]
            return any(n.endswith(".ncx") for n in names) or any(
                n.endswith("nav.xhtml") for n in names)
        except Exception:
            return False  # 损坏或非 zip（PalmDB mobi/azw3）→ 视为无目录
    if ext == ".pdf":
        try:
            import fitz
            doc = fitz.open(str(path))
            try:
                return len(doc.get_toc()) > 0
            finally:
                doc.close()
        except Exception:
            return False
    return False


def main():
    total = {"epub": 0, "pdf": 0, "other": 0}
    no_nav: list[dict] = []
    unknown: list[dict] = []
    with_nav = 0
    broken = 0
    for root in ROOTS:
        base = Path(root)
        if not base.exists():
            print(f"[跳过] {root} 不存在")
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in EXTS:
                continue
            ext = p.suffix.lower()
            if ext == ".epub":
                total["epub"] += 1
            elif ext == ".pdf":
                total["pdf"] += 1
            else:
                total["other"] += 1
            try:
                ok = has_nav(p)
            except Exception:
                ok = None
            entry = {"path": str(p), "name": p.name, "ext": ext,
                     "size": p.stat().st_size if p.exists() else 0}
            if ok is True:
                with_nav += 1
            elif ok is False:
                no_nav.append(entry)
            else:
                broken += 1
                unknown.append(entry)
            if (with_nav + len(no_nav) + broken) % 50 == 0:
                print(f"  进度: 已扫描 {with_nav + len(no_nav) + broken} ...", flush=True)
    out = {"scanned": sum(total.values()), "with_nav": with_nav,
           "no_nav": len(no_nav), "unknown": len(unknown), "books": no_nav}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成: 扫描 {sum(total.values())} 本 | 有目录 {with_nav} | "
          f"无目录 {len(no_nav)} | 无法判断 {len(unknown)}")
    print(f"无目录清单已保存: {OUT}")


if __name__ == "__main__":
    main()
