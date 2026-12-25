# -*- coding: utf-8 -*-
"""诊断构建失败：检查标题里的 Windows 非法文件名字符，以及 spine href 的 URL 编码问题。"""

import os
import re
import sqlite3
import sys
import zipfile
from posixpath import normpath
from xml.etree import ElementTree as ET

PROJ = r"<WORKSPACE>\agentworkplace2\epub-translator\projects"
BAD = set('\\/:*?"<>|')


def check(pid: str) -> None:
    db = os.path.join(PROJ, pid, "state.db")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    meta = dict(con.execute("select key,value from meta"))
    title = meta.get("title", "")
    print(f"--- {pid} ---")
    print(f"  title = {title!r}")
    bad = [c for c in title if c in BAD]
    print(f"  Windows 非法字符: {bad if bad else '无'}")

    outname = f"{title}（译文）.epub"
    outpath = os.path.join(PROJ, pid, "output", outname)
    print(f"  目标文件: {outname}")
    try:
        with open(outpath, "ab"):
            pass
        os.remove(outpath)
        print("  → 可写 ✓")
    except Exception as e:  # noqa: BLE001
        print(f"  → 写入失败 ✗ {type(e).__name__}: {e}")

    # spine href 编码检查
    src = os.path.join(PROJ, pid, "book.epub")
    if os.path.exists(src):
        try:
            z = zipfile.ZipFile(src)
            names = set(z.namelist())
            root = ET.fromstring(z.read("META-INF/container.xml"))
            opf = next((rf.get("full-path", "") for rf in root.iter() if rf.tag.endswith("rootfile")), "")
            tree = ET.fromstring(z.read(opf))
            d = opf.rsplit("/", 1)[0] + "/" if "/" in opf else ""
            raw_miss = enc_miss = 0
            for item in tree.iter():
                if not (item.tag.endswith("}item") or item.tag == "item"):
                    continue
                h = item.get("href", "")
                p = h.replace("\\", "/")
                p = p.lstrip("/") if p.startswith("/") else normpath(d + p)
                if p in names:
                    continue
                raw_miss += 1
                if "%" in p and p.replace("%20", " ") in names:
                    enc_miss += 1
            print(f"  manifest 缺失 href: {raw_miss}（其中 {enc_miss} 个是 %20 编码导致的误判）")
        except Exception as e:  # noqa: BLE001
            print("  spine 检查失败:", e)
    print()


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    for pid in sys.argv[1:] or ["75d36da8", "2eb63a0a"]:
        check(pid)
