# -*- coding: utf-8 -*-
"""术语表落地核查：源文出现该词时，译文里有没有用指定译名。

用法：
    C:\\py\\python.exe tools\\check_glossary.py <pid> [pid ...]

注意：命中率不是越高越好——**低命中要先看是不是自己的术语表建错了**
（典型：把 demonym「Naggarothi→纳迦罗斯人」写死，而中文其实该用「纳迦罗斯领主」）。
想接受多种写法，往 VARIANTS 里加同义词即可。
"""
import os
import re
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJ = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "projects")

# 同一术语可接受的其它中文写法（核查时算命中）
VARIANTS = {
    "scalar": ["标量", "数量", "数乘", "纯量"],
    "scalar product": ["数量积", "标量积", "内积", "点积"],
    "Naggarothi": ["纳迦罗斯"],
    "image": ["像", "图像"],
    "span": ["张成", "生成", "张出"],
    "field": ["域", "体"],
    "degree": ["次数", "度"],
    "proof": ["证明", "证"],
    "rank": ["秩", "阶"],
}


def check(pid: str) -> None:
    db = os.path.join(PROJ, pid, "state.db")
    if not os.path.exists(db):
        print(f"✗ 找不到项目 {pid}（{db}）")
        return
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    title = ""
    try:
        title = conn.execute("SELECT value FROM meta WHERE key='title'").fetchone()["value"]
    except Exception:
        pass
    rows = conn.execute(
        "SELECT term, trans FROM glossary WHERE direction='en2zh' OR direction='both'").fetchall()
    blocks = conn.execute(
        "SELECT text, translation FROM blocks WHERE COALESCE(translation,'')<>''").fetchall()
    print(f"\n{'=' * 64}\n{pid}  {title}")
    print(f"  术语表 {len(rows)} 条｜已译块 {len(blocks)}")
    if not rows:
        print("  （无术语表，跳过）")
        conn.close()
        return

    tot_hit = tot_tot = 0
    weak = []
    for r in rows:
        term, zh = r["term"], r["trans"]
        accept = [zh] + VARIANTS.get(term, [])
        pat = re.compile(r"(?<![A-Za-z])" + re.escape(term) + r"(?![A-Za-z])", re.I)
        hit = n = 0
        for b in blocks:
            if pat.search(b["text"] or ""):
                n += 1
                if any(a in (b["translation"] or "") for a in accept):
                    hit += 1
        if not n:
            continue
        tot_hit += hit
        tot_tot += n
        if hit / n < 0.9:
            weak.append((hit / n, term, zh, n, hit))
    for rate, term, zh, n, hit in sorted(weak):
        print(f"  ⚠ {term} → {zh}：{hit}/{n} = {rate * 100:.0f}%")
    if tot_tot:
        print(f"  → 总体命中率 {tot_hit}/{tot_tot} = {tot_hit / tot_tot * 100:.1f}%")
    print("  （命中率低先怀疑术语表本身：见文件头注释）")
    conn.close()


if __name__ == "__main__":
    pids = [a for a in sys.argv[1:] if not a.startswith("-")]
    if not pids:
        print(__doc__)
        sys.exit(1)
    for p in pids:
        check(p)
