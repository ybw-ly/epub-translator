# -*- coding: utf-8 -*-
"""穷举三本书里 Trazyn / Orikan / Solemnace 的**全部**中文变体写法。"""
import sqlite3, sys, os, re, collections

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PIDS = sys.argv[1:] or ["74298d47", "1f1a54dc", "0c994ed2"]
PATTERNS = {
    "Trazyn":    r"[一-鿿]?(?:特拉|塔拉|崔拉)[一-鿿]",
    "Orikan":    r"[一-鿿]?(?:奥|欧|澳)[一-鿿]?(?:里|瑞|利|律)[一-鿿](?:坎|康|罕)",
    "Solemnace": r"索[一-鿿]?[勒莱]姆纳[一-鿿]?",
}

base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for pid in PIDS:
    db = os.path.join(base, "projects", pid, "state.db")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT text,translation FROM blocks WHERE kind='elem' AND status='done'").fetchall()
    conn.close()
    print(f"===== {pid} ({len(rows)} 块) =====")
    for name, rx in PATTERNS.items():
        pat = re.compile(rx)
        stat = collections.Counter()
        blocks = collections.Counter()
        for r in rows:
            t = r["text"] or ""
            z = r["translation"] or ""
            if not re.search(r"\b" + name, t):
                continue
            found = set()
            for m in pat.finditer(z):
                stat[m.group()] += 1
                found.add(m.group())
            for f in found:
                blocks[f] += 1
        print(f"  {name}:")
        if not stat:
            print("     （未匹配到任何中文形态）")
        for k, v in stat.most_common(12):
            print(f"     {k!r:<16} 出现{v:>5}次  覆盖{blocks[k]:>4}块")
    print()
