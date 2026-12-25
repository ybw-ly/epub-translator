# -*- coding: utf-8 -*-
"""把三本书译文里的专名统一到通行口径：塔拉辛 / 欧瑞坎 / 索勒姆纳斯。

改的是 state.db 的 blocks.translation，改完需重新 build 才会进成品。
用法: python tools/trazyn_normalize.py [--dry]
"""
import sqlite3, sys, os, re

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
DRY = "--dry" in sys.argv

MAP = [
    ("特拉津", "塔拉辛"),
    ("特拉赞", "塔拉辛"),
    ("特拉辛", "塔拉辛"),
    ("奥里坎", "欧瑞坎"),
    ("欧里坎", "欧瑞坎"),
    ("索莱姆纳斯", "索勒姆纳斯"),
    ("索勒姆纳克", "索勒姆纳斯"),
]

# 变体太多、逐个列易漏（原稿就漏过一次）：改用正则兜住
REGEX_MAP = [
    (r"索[勒莱]姆纳(?!斯)", "索勒姆纳斯"),      # 索勒姆纳 / 索莱姆纳 / 索勒姆纳克 …
    (r"菲[利莉][娅阿亚]斯", "菲利亚斯"),        # 菲利娅斯 / 菲利阿斯 / 菲莉亚斯 …
    (r"[奥欧][里瑞][坎康]", "欧瑞坎"),          # 奥里坎 / 欧里坎 / 奥瑞坎 …
]

PIDS = [("74298d47", "The Infinite and the Divine"),
        ("1f1a54dc", "War in the Museum"),
        ("0c994ed2", "The Bleeding Stars"),
        ("8b5b39d5", "Mindshackle"),
        ("cecd6c24", "The Wicked and the Warped")]

PIDS = [("74298d47", "The Infinite and the Divine"),
        ("1f1a54dc", "War in the Museum"),
        ("0c994ed2", "The Bleeding Stars"),
        ("8b5b39d5", "Mindshackle"),
        ("cecd6c24", "The Wicked and the Warped")]

base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

for pid, name in PIDS:
    db = os.path.join(base, "projects", pid, "state.db")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT id,translation FROM blocks WHERE translation IS NOT NULL AND translation!=''").fetchall()
    total = 0
    per = {}
    updates = []
    for r in rows:
        z = r["translation"]
        nz = z
        for a, b in MAP:
            if a in nz:
                c = nz.count(a)
                nz = nz.replace(a, b)
                per[a] = per.get(a, 0) + c
                total += c
        for rx, b in REGEX_MAP:
            nz2, k = re.subn(rx, b, nz)
            if k:
                per[rx] = per.get(rx, 0) + k
                total += k
                nz = nz2
        if nz != z:
            updates.append((nz, r["id"]))
    print(f"== {name} ({pid})  命中 {len(updates)} 块 / 替换 {total} 处")
    for a, b in MAP:
        if per.get(a):
            print(f"     {a} -> {b}   {per[a]} 处")
    if not DRY:
        conn.executemany("UPDATE blocks SET translation=? WHERE id=?", updates)
        conn.commit()
    conn.close()
    print()
print("（--dry 干跑，未写入）" if DRY else "已写入。请重新 build 三本书。")
