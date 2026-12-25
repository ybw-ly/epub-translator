# -*- coding: utf-8 -*-
"""定点校对：对给定英文正则，打印源块/译块样本，并统计残留英文、未译块。
用法: python tools/trazyn_qa2.py <pid> [--pat Praxa] [--samples 2]
"""
import sqlite3, sys, os, re, collections

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PID = sys.argv[1]
SAMPLES = 2
if "--samples" in sys.argv:
    SAMPLES = int(sys.argv[sys.argv.index("--samples") + 1])
PAT = None
if "--pat" in sys.argv:
    PAT = sys.argv[sys.argv.index("--pat") + 1]

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "projects", PID, "state.db")
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
rows = conn.execute("SELECT id,text,translation,status FROM blocks WHERE kind='elem' AND status='done'").fetchall()
conn.close()
pairs = [(r["id"], r["text"] or "", r["translation"] or "") for r in rows]
print(f"### {PID}  已完成 elem 块 {len(pairs)}\n")

if PAT:
    pat = re.compile(PAT)
    hit = [p for p in pairs if pat.search(p[1])]
    print(f"--- /{PAT}/ 命中 {len(hit)} 块 ---")
    for i, t, z in hit[:SAMPLES]:
        print(f"[块 {i}]\n  源: {t[:300]}\n  译: {z[:300]}\n")
    # 该词附近的中文形态统计
    cnt = collections.Counter()
    for _, t, z in hit:
        for m in pat.finditer(t):
            seg = t[m.end():m.end() + 24]
            if re.match(r"[ ][A-Za-z]", seg):
                cnt[seg.split(",")[0].split(".")[0].strip()[:22]] += 1
    if cnt:
        print("  该词后接的英文片段（看是否真是同一个名字）:", cnt.most_common(6), "\n")

# ---- 未译/残留英文块 ----
def cjk_ratio(s):
    c = sum(1 for ch in s if "一" <= ch <= "鿿")
    return c / max(1, len(s))

untranslated = [(i, t, z) for i, t, z in pairs if cjk_ratio(z) < 0.15]
print(f"--- 中文占比 <15% 的块（疑似未译/英文残留）：{len(untranslated)} ---")
for i, t, z in untranslated[:12]:
    print(f"[块 {i}] 源: {t[:90]!r}\n         译: {z[:90]!r}")
if len(untranslated) > 12:
    print(f"  …另有 {len(untranslated)-12} 块")
print()

# ---- 格式残留 ----
for name, rx in [("花括号占位符", r"\{\{[^}]*\}\}"), ("Markdown 星号", r"\*\*"),
                 ("U+FFFD", "�"), ("控制字符", r"[\x00-\x08\x0b\x0c\x0e-\x1f]")]:
    n = sum(1 for _, _, z in pairs if re.search(rx, z))
    print(f"  {name}: {n} 块")
