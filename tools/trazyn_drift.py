# -*- coding: utf-8 -*-
"""专名漂移扫描：对每个英文专名，列出其所有中文译法（同长度、高命中率），标出不一致。"""
import sqlite3, sys, os, re, collections

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

NAMES = ["Trazyn", "Orikan", "Solemnace", "Nephreth", "Phillias", "Praxamedes",
         "Aeschelus", "Ossuaria", "Ammunos", "Nihilakh", "Mandragora", "Cepharil",
         "Baalbehk", "Koloma", "Serenade", "Vulkan", "Sautekh", "Nekthyst",
         "Lychguard", "Cryptek", "Deceiver", "Codex", "Scythe"]


def ngrams(s, lo=2, hi=6):
    out = set()
    for run in re.findall(r"[一-鿿]+", s or ""):
        for n in range(lo, hi + 1):
            for i in range(len(run) - n + 1):
                out.add(run[i:i + n])
    return out


def scan(pid):
    db = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "projects", pid, "state.db")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT text,translation FROM blocks WHERE kind='elem' AND status='done'").fetchall()
    conn.close()
    pairs = [(r["text"] or "", r["translation"] or "") for r in rows]
    bg = collections.Counter()
    for _, z in pairs:
        for g in ngrams(z):
            bg[g] += 1
    N = max(1, len(pairs))
    print(f"===== {pid}  ({N} 块) =====")
    for T in NAMES:
        pat = re.compile(r"\b" + re.escape(T) + r"\w*")
        hit = [z for t, z in pairs if pat.search(t)]
        if len(hit) < 3:
            continue
        df = collections.Counter()
        for z in hit:
            for g in ngrams(z):
                df[g] += 1
        n = len(hit)
        cand = [(g, d) for g, d in df.items() if d >= max(3, 0.45 * n) and d / bg[g] >= 0.75]
        # 去掉被更长候选包含的短候选
        cand.sort(key=lambda x: (-len(x[0]), -x[1]))
        kept = []
        for g, d in cand:
            if any(g in k and len(k) > len(g) for k, _ in kept):
                continue
            kept.append((g, d))
        kept = [k for k in kept if len(k[0]) >= 3][:6]
        if not kept:
            continue
        flag = "  ⚠ 多译法" if len(kept) > 1 else ""
        s = "  ".join(f"{g}×{d}({d/n:.0%})" for g, d in kept)
        print(f"  {T:<14} {n:>4}块 → {s}{flag}")
    print()


if __name__ == "__main__":
    for pid in [a for a in sys.argv[1:] if not a.startswith("--")]:
        scan(pid)
