# -*- coding: utf-8 -*-
"""把余额一路蹬完：按 4 本一波持续喂 run_batch，直到余额见底或队列跑空。

与上一版的差别（2026-12-04 修）：
- 完成判据改成「剩余**正文**块」= (n_blocks - n_img) - n_done，<= TOL 就算完成。
  图片块永远不会 translate（那是在等 OCR），按 n_done<n_blocks 判断会死循环。
- 每本最多重试 MAX_RETRY 轮，之后丢弃并记录，避免在同一本上打转。

用法（后台）：
    C:\\py\\python.exe -u tools\\burn_supervisor.py <candidates.json> [--wave 4]
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
import wave_guard as guard
import math

B = "http://127.0.0.1:8766"
STOP_BALANCE = 2.0
TOL = 2          # 剩余正文块 <= 2 认为完成（残留多为非正文碎片）
MAX_RETRY = 2
PY = r"C:\py\python.exe"
CWD = r"<WORKSPACE>\agentworkplace2\epub-translator"


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def db_rem(pid):
    """剩余**正文**块：直接查 state.db。API 的 n_img 常常是 0，按它算会把图片块当成欠翻。"""
    db = os.path.join(CWD, "projects", pid, "state.db")
    if not os.path.exists(db):
        raise FileNotFoundError("missing state")
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        n = con.execute("select count(*) from blocks where status!='done' and kind!='img'").fetchone()[0]
        con.close()
        return n
    except Exception:  # noqa: BLE001
        raise


def stats(pid):
    d = json.loads(urllib.request.urlopen(f"{B}/api/projects/{pid}/stats", timeout=60).read().decode())
    st, active = guard.status(d)
    return st, db_rem(pid), active


def balance():
    try:
        k = json.load(open(os.path.join(CWD, "data", "settings.json"), encoding="utf-8"))["api_key"]
        req = urllib.request.Request(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": "Bearer " + k},
        )
        d = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
        for x in d.get("balance_infos", []):
            if x.get("currency") == "CNY":
                return float(x.get("total_balance") or 0)
    except Exception as e:  # noqa: BLE001
        log(f"余额查询失败 {type(e).__name__}: {str(e)[:80]}")
    return None


def supervise(cand, wave):
    if not cand or wave < 1 or not all(guard.valid_pid(c.get("pid")) for c in cand):
        return 2
    todo = list(dict.fromkeys(c["pid"] for c in cand))
    remaining = {}
    for pid in todo:
        if guard.stopped():
            return 3
        st, rem, active = stats(pid)
        if active:
            log("已有任务，未接管")
            return 3
        if rem > TOL:
            remaining[pid] = st["n_blocks"]
    todo = sorted(remaining, key=remaining.get)
    stall = 0
    retries = {}
    exhausted = False
    while todo:
        if guard.stopped():
            return 3
        bal = balance()
        if bal is None or not math.isfinite(bal) or bal < STOP_BALANCE:
            log("余额未知或低于阈值，停止")
            return 3
        chunk, todo = todo[:wave], todo[wave:]
        before = {}
        for pid in chunk:
            st, rem, active = stats(pid)
            if active:
                return 3
            if rem > TOL:
                before[pid] = (st["n_done"], st["n_blocks"])
        if not before:
            continue
        if guard.stopped():
            return 3
        run = subprocess.run([PY, "-u", "tools/run_batch.py", *before, "--wave", str(len(before)),
                              "--bs", "16"], cwd=CWD, timeout=7500,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        if run.returncode:
            log("子任务未确认，停止后续波次")
            return 2
        delta = 0
        retry = []
        for pid, (old, size) in before.items():
            st, rem, active = stats(pid)
            if active or st["n_blocks"] != size or st["n_done"] < old:
                return 2
            delta += st["n_done"] - old
            if rem > TOL:
                retries[pid] = retries.get(pid, 0) + 1
                if retries[pid] <= MAX_RETRY:
                    retry.append(pid)
                else:
                    exhausted = True
        log(f"本波新增 {delta} 块，未完成待重试 {len(retry)} 项")
        stall = 0 if delta else stall + 1
        if stall >= 2 and retry:
            log("连续两波无新增，停止")
            return 2
        todo = retry + todo
    return 2 if exhausted else 0


def main():
    if guard.stopped():
        return 3
    try:
        with guard.exclusive("burn_supervisor"):
            with open(sys.argv[1], encoding="utf-8-sig") as f:
                cand = json.load(f)
            wave = int(sys.argv[sys.argv.index("--wave")+1]) if "--wave" in sys.argv else 4
            return supervise(cand, wave)
    except Exception as exc:
        log("未完成，状态未知或已有实例：" + type(exc).__name__)
        return 2


if __name__ == "__main__":
    sys.exit(main())
