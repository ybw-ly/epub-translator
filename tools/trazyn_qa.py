# -*- coding: utf-8 -*-
"""译文校对辅助：用「源块↔译块」的 1:1 对应，自动抽出每个英文专名的所有中文译法，
按「出现在含该名的块里」的比例排序，从而定位译名不一致。

用法: python tools/trazyn_qa.py <pid> [pid...] [--min 3] [--top 6]
"""
import sqlite3, sys, os, re, collections

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

STOP = set("""the a an and or but if of to in on at for with from by as is are was were be been
being that this these those it its he she they them his her their you your i we our not no
so then than there here when where which who whom what how all any both each few more most
other some such only own same too very can will just do does did done have has had having
but into over under again further once during before after above below up down out off
sir mr mrs lord lady brother captain""".split())


def chinese_ngrams(s, lo=2, hi=6):
    out = set()
    for run in re.findall(r"[一-鿿]+", s or ""):
        for n in range(lo, hi + 1):
            for i in range(len(run) - n + 1):
                out.add(run[i:i + n])
    return out


def proper_nouns(texts, topn=80):
    cnt = collections.Counter()
    for t in texts:
        for w in re.findall(r"\b[A-Z][a-z]{2,}\b", t or ""):
            if w.lower() in STOP:
                continue
            cnt[w] += 1
    return [w for w, c in cnt.most_common(topn) if c >= 3]


def qa(pid, min_blocks=3, top=6):
    db = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "projects", pid, "state.db")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT text, translation FROM blocks WHERE kind='elem' AND status='done'").fetchall()
    conn.close()
    if not rows:
        print(f"{pid}: 无已完成块")
        return
    pairs = [(r["text"] or "", r["translation"] or "") for r in rows]

    # 背景：所有中文 n-gram 的块级 DF
    all_df = collections.Counter()
    for _, zh in pairs:
        for g in chinese_ngrams(zh):
            all_df[g] += 1

    terms = proper_nouns([t for t, _ in pairs])
    rep = []
    for T in terms:
        pat = re.compile(r"\b" + re.escape(T) + r"\b")
        hit = [(t, z) for t, z in pairs if pat.search(t)]
        if len(hit) < min_blocks:
            continue
        df = collections.Counter()
        for _, z in hit:
            for g in chinese_ngrams(z):
                df[g] += 1
        n = len(hit)
        cand = []
        for g, d in df.items():
            if d < min_blocks:
                continue
            ratio_here = d / n
            ratio_bg = all_df[g] / max(1, len(pairs))
            # 该 n-gram 在含本名的块里出现得远多于全局 → 疑似本名的译法
            if ratio_here >= 0.5 and ratio_bg > 0 and ratio_here / ratio_bg >= 1.8:
                cand.append((g, d, ratio_here, ratio_bg))
        # 去掉被更长候选包含的短候选
        cand.sort(key=lambda x: (-len(x[0]), -x[1]))
        kept = []
        for g, d, rh, rb in cand:
            if any(g != k[0] and g in k[0] and k[1] >= d for k in kept):
                continue
            kept.append((g, d, rh, rb))
        kept.sort(key=lambda x: -x[1])
        if len(kept) >= 2:
            rep.append((T, n, kept[:top]))
    rep.sort(key=lambda x: -x[1])

    print(f"===== {os.path.basename(db)[:-9]}  {pid}  块 {len(pairs)} =====")
    if not rep:
        print("  未发现同名多译（>1 种译法）的专名。")
    for T, n, cands in rep[:40]:
        s = "  ".join(f"{g}×{d}({rh:.0%})" for g, d, rh, rb in cands)
        print(f"  {T:<22} 出现{n:>4}块 → {s}")
    print()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mn = 3
    if "--min" in sys.argv:
        mn = int(sys.argv[sys.argv.index("--min") + 1])
    for pid in args:
        qa(pid, min_blocks=mn)
