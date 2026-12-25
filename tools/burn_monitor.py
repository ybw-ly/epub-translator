# -*- coding: utf-8 -*-
"""前台监视器：原地刷新的单行进度盘（转圈 + 逐本进度条 + 余额 + ETA）。

    C:\\py\\python.exe -u tools\\burn_monitor.py tools\\burn_queue.json

Ctrl+C 退出，不影响后台翻译。
"""
import json
import sys
import time
import urllib.request

B = "http://127.0.0.1:8766"
CWD = r"<WORKSPACE>\agentworkplace2\epub-translator"
START_BALANCE = 137.21
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
TOL = 3


import wave_guard as guard


def stats(pid):
    d = json.loads(urllib.request.urlopen(f"{B}/api/projects/{pid}/stats", timeout=15).read().decode())
    st, active = guard.status(d)
    rem = (st["n_blocks"] - (st.get("n_img") or 0)) - st["n_done"]
    return st, rem, active


def balance():
    try:
        k = json.load(open(CWD + r"\data\settings.json", encoding="utf-8"))["api_key"]
        req = urllib.request.Request("https://api.deepseek.com/user/balance",
                                     headers={"Authorization": "Bearer " + k})
        d = json.loads(urllib.request.urlopen(req, timeout=15).read().decode())
        for x in d.get("balance_infos", []):
            if x.get("currency") == "CNY":
                return float(x.get("total_balance") or 0)
    except Exception:  # noqa: BLE001
        return None
    return None


def bar(done, total, width=16):
    if total <= 0:
        return " " * width
    f = int(width * min(done / total, 1.0))
    return "█" * f + "░" * (width - f)


def fmt(n):
    return f"{n/1000:.1f}k" if n >= 10000 else str(n)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "tools/burn_queue.json"
    cand = json.load(open(path, encoding="utf-8"))
    pids = [c["pid"] for c in cand]
    names = {c["pid"]: c["name"] for c in cand}
    total_all = sum(c.get("blocks", 0) for c in cand)

    if not pids or not all(map(guard.valid_pid, pids)) or guard.stopped():
        return 3
    failures = 0
    bal = balance()
    spent0 = START_BALANCE - bal if bal is not None else 0
    t0 = time.time()
    base_done = None
    i = 0
    last_bal_t = 0
    try:
        while True:
            if guard.stopped():
                return 3
            lost = 0
            done = tot = 0
            running = []
            for pid in pids:
                try:
                    st, rem, r = stats(pid)
                    done += st["n_done"]
                    tot += st["n_blocks"]
                    if r:
                        running.append((pid, st["n_done"], st["n_blocks"]))
                except Exception:  # noqa: BLE001
                    lost += 1
            if lost:
                failures += 1
                print(f"监控失联 {lost}/{len(pids)}，进度未知，连续 {failures} 次")
                if failures >= 3:
                    return 2
                time.sleep(2)
                continue
            failures = 0
            if base_done is None:
                base_done = done
            el = time.time() - t0
            rate = (done - base_done) / el if el > 5 else 0
            now = time.time()
            if now - last_bal_t > 60:
                bal = balance()
                last_bal_t = now
            spent = START_BALANCE - bal if bal is not None else spent0
            eta = ""
            if rate > 0.5 and tot > done:
                remain = tot - done
                eta = f" ETA {remain/rate/60:.0f}分"
            spin = SPIN[i % len(SPIN)]
            head = (f"{spin} 总 {bar(done, tot)} {done}/{tot} 块 "
                    f"({done*100/max(tot,1):.1f}%) {rate:.0f}块/秒{eta} "
                    f"| 余额 ¥{bal if bal is not None else '?':} 已花 ¥{spent:.2f}")
            line = [head]
            for pid, d, t in running[:4]:
                line.append(f"   {pid} {bar(d, t, 12)} {fmt(d)}/{fmt(t)} {names.get(pid, '')[:28]}")
            if not running:
                line.append("   （暂无在跑的项目）")
            sys.stdout.write("\r" + "\033[2K" + line[0])
            for extra in line[1:]:
                sys.stdout.write("\n\033[2K" + extra)
            sys.stdout.write(f"\033[{len(line)-1}A")
            sys.stdout.flush()
            i += 1
            time.sleep(2)
    except KeyboardInterrupt:
        print("\n监视器退出（后台翻译仍在继续）。")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
