# -*- coding: utf-8 -*-
"""批量驱动翻译：按波次启动，波内并行，跑完一波再起下一波。

用法：
    C:\\py\\python.exe tools\\run_batch.py <pid1> <pid2> ... [--wave 4] [--bs 16]
"""

import json
import sys
import time

import requests

# 2026-11-25：8765 被别的项目占用，译书在 8766。可用 TRANSLATOR_PORT 覆盖。
B = "http://127.0.0.1:%s" % __import__("os").environ.get("TRANSLATOR_PORT", "8766")


import argparse
import wave_guard as guard


def execute(pids, wave, bs, sess, timeout=7200):
    for w in range(0, len(pids), wave):
        batch = pids[w:w+wave]
        deadline = time.monotonic() + timeout
        def limit(seconds):
            left = deadline - time.monotonic()
            if left <= 0 or guard.stopped():
                raise TimeoutError("停止或到达波次时限")
            return min(seconds, left)
        def current(pid):
            reply = sess.get(f"{B}/api/projects/{pid}/stats", timeout=limit(60))
            reply.raise_for_status()
            return guard.status(reply.json())
        for pid in batch:
            if current(pid)[1]:
                return 3
        for pid in batch:
            reply = sess.post(f"{B}/api/projects/{pid}/translate/start",
                              json={"concurrency": 8, "batch_size": bs}, timeout=limit(120))
            reply.raise_for_status()
            if reply.json().get("ok") is not True:
                return 2
        while True:
            time.sleep(limit(20))
            states = [current(pid) for pid in batch]
            limit(1)
            print("进度", [(s["n_done"], s["n_blocks"]) for s, _ in states])
            if not any(active for _, active in states):
                print("本波已停止运行，剩余正文由监督器复核")
                break
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pids", nargs="+")
    parser.add_argument("--wave", type=int, default=4)
    parser.add_argument("--bs", type=int, default=16)
    args = parser.parse_args()
    if args.wave <= 0 or args.bs <= 0 or not all(map(guard.valid_pid, args.pids)):
        return 2
    if guard.stopped():
        return 3
    try:
        with guard.exclusive("run_batch"), requests.Session() as sess:
            sess.trust_env = False
            return execute(list(dict.fromkeys(args.pids)), args.wave, args.bs, sess)
    except Exception as exc:
        print("状态未确认，停止后续波次", type(exc).__name__)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
