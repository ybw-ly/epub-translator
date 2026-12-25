# -*- coding: utf-8 -*-
"""把新抓到的桌游/FR/龙枪书导入译书，并按预算挑出本轮要翻的队列。

用法：python import_new_books.py [--budget-blocks 150000]
输出：tools/translate_manifest_new.json（pid/name/blocks/src）
      tools/burn_queue4.json（本轮队列，按块数从小到大凑预算）
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import urllib.request

CWD = r"<WORKSPACE>\agentworkplace2\epub-translator"
TOOLS = os.path.join(CWD, "tools")
B = "http://127.0.0.1:8766"
DIRS = [
    r"<DRIVE>\02-Books\电子书\桌游衍生",
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\被遗忘的国度（Forgotten Realms）",
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\龙枪正典",
]


def norm(s):
    return os.path.splitext(os.path.basename(s))[0].strip().lower()


def known():
    ks = set()
    for f in glob.glob(os.path.join(TOOLS, "*.json")):
        try:
            data = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, list):
            for it in data:
                if isinstance(it, dict):
                    for k in ("name", "src", "title"):
                        v = it.get(k)
                        if isinstance(v, str) and v:
                            ks.add(norm(v))
    return ks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-blocks", type=int, default=150000)
    args = ap.parse_args()

    ks = known()
    files = []
    for d in DIRS:
        for dp, dn, fn in os.walk(d):
            for f in fn:
                if not f.lower().endswith(".epub"):
                    continue
                if any(t in f for t in ("（译文）", "(译文)", "（对照）", "(对照)")):
                    continue
                if any("\u4e00" <= ch <= "\u9fff" for ch in f):
                    continue
                p = os.path.join(dp, f)
                if norm(p) in ks:
                    continue
                if os.path.getsize(p) < 80_000:
                    continue
                files.append(p)
    print(f"待导入 {len(files)} 本", flush=True)
    man = os.path.join(TOOLS, "translate_manifest_new.json")
    if files:
        chunk = 40
        allrows = []
        for i in range(0, len(files), chunk):
            part = files[i:i + chunk]
            m = os.path.join(TOOLS, f"_new_{i//chunk}.json")
            cmd = [sys.executable, os.path.join(TOOLS, "import_batch.py")] + part + \
                  ["--epub-only", "--manifest", m]
            subprocess.run(cmd, cwd=CWD, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                allrows += json.load(open(m, encoding="utf-8"))
            except Exception:
                pass
            print(f"  导入 {min(i+chunk, len(files))}/{len(files)}，累计 {len(allrows)}", flush=True)
        json.dump(allrows, open(man, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"清单 {man}：{len(allrows)} 条", flush=True)
    else:
        allrows = []

    rows = sorted(allrows, key=lambda x: x.get("blocks", 0))
    acc, sel = 0, []
    for r in rows:
        if acc + r.get("blocks", 0) > args.budget_blocks:
            continue
        sel.append({"pid": r["pid"], "name": r["name"], "blocks": r["blocks"]})
        acc += r["blocks"]
    out = os.path.join(TOOLS, "burn_queue4.json")
    json.dump(sel, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"本轮队列 {len(sel)} 本 / {acc} 块 -> {out}", flush=True)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    main()
