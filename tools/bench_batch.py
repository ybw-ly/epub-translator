# -*- coding: utf-8 -*-
"""端到端 A/B 基准：同一批块，不同 batch_size 各跑一遍，对比 token 开销。

用法： C:\\py\\python.exe tools\\bench_batch.py [项目pid] [块数] [batch列表...]
       C:\\py\\python.exe tools\\bench_batch.py 2cf61bb6 200 16 8 4
"""

import sqlite3
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
B = "http://127.0.0.1:8765"


def main() -> int:
    pid = sys.argv[1] if len(sys.argv) > 1 else "2cf61bb6"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 200
    batches = [int(x) for x in sys.argv[3:]] or [16, 8, 4]

    dbp = ROOT / "projects" / pid / "state.db"
    if not dbp.exists():
        print("找不到 state.db:", dbp)
        return 1

    sess = requests.Session()
    sess.trust_env = False

    ids_sql = (
        "SELECT id FROM blocks WHERE translation IS NOT NULL AND translation!='' "
        f"AND length(text)>120 ORDER BY id LIMIT {n}"
    )

    def reset() -> int:
        c = sqlite3.connect(dbp)
        cur = c.execute(f"UPDATE blocks SET status='pending' WHERE id IN ({ids_sql})")
        c.commit()
        got = cur.rowcount
        c.close()
        return got

    def run(bs: int):
        d0 = sess.get(f"{B}/api/projects/{pid}/stats", timeout=60).json()
        bd, bi, bo = d0["stats"]["n_done"], d0["tokens"]["in"], d0["tokens"]["out"]
        sess.post(
            f"{B}/api/projects/{pid}/translate/start",
            json={"concurrency": 8, "batch_size": bs},
            timeout=120,
        )
        d = d0
        for _ in range(60):
            time.sleep(6)
            d = sess.get(f"{B}/api/projects/{pid}/stats", timeout=60).json()
            if not d.get("running"):
                break
        nd = d["stats"]["n_done"] - bd
        ni = d["tokens"]["in"] - bi
        no = d["tokens"]["out"] - bo
        return nd, ni, no

    print(f"项目 {pid}｜每次重置 {n} 块｜batch 轮测 {batches}")
    print()
    print(f"{'batch':>6} {'完成块':>8} {'单块输入':>10} {'单块输出':>10} {'总输入':>12} {'总输出':>12}")
    for bs in batches:
        got = reset()
        time.sleep(2)
        nd, ni, no = run(bs)
        if nd:
            print(f"{bs:>6} {nd:>8} {ni/nd:>10.0f} {no/nd:>10.0f} {ni:>12,} {no:>12,}")
        else:
            print(f"{bs:>6}   未完成（重置 {got} 块）")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
