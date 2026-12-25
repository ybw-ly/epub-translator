# -*- coding: utf-8 -*-
"""批量导入书籍到译书。用法：
    C:\\py\\python.exe tools\\import_batch.py                     # 导入内置的两个系列
    C:\\py\\python.exe tools\\import_batch.py <目录|文件> ...      # 目录递归、文件直接收
    --epub-only   只要 epub
    --manifest <路径>  把 pid -> 源文件 的映射写成 json（供归档用）
"""

import json
import os
import sys
from pathlib import Path

import requests

# 2026-11-25：8765 被别的项目（global-news-timeline）占用，译书改起在 8766。
# 可用环境变量 TRANSLATOR_PORT 覆盖；默认仍取 8766（8765 上的服务不是译书）。
B = "http://127.0.0.1:%s" % os.environ.get("TRANSLATOR_PORT", "8766")
EXTS = (".epub", ".pdf", ".mobi", ".azw3")

SERIES = [
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\中古战锤（Warhammer Fantasy）\Gotrek & Felix 系列",
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\凯法斯·凯恩（Ciaphas Cain）",
]


def collect(paths, exts):
    out = []
    for p in paths:
        if os.path.isfile(p):
            if p.lower().endswith(exts):
                out.append(p)
        elif os.path.isdir(p):
            for root, _, files in os.walk(p):
                for f in sorted(files):
                    if f.lower().endswith(exts):
                        out.append(os.path.join(root, f))
        else:
            print("  [skip] 路径不存在:", p)
    return sorted(set(out))


def main() -> int:
    argv = sys.argv[1:]
    exts = (".epub",) if "--epub-only" in argv else EXTS
    manifest = ""
    if "--manifest" in argv:
        i = argv.index("--manifest")
        manifest = argv[i + 1] if i + 1 < len(argv) else ""
        del argv[i:i + 2]
    paths = [a for a in argv if not a.startswith("--")] or SERIES
    files = collect(paths, exts)
    print(f"待导入 {len(files)} 本")
    print()

    sess = requests.Session()
    sess.trust_env = False

    results = []
    for i, p in enumerate(files, 1):
        name = os.path.basename(p)
        try:
            with open(p, "rb") as fh:
                r = sess.post(
                    f"{B}/api/projects/upload",
                    files={"file": (name, fh, "application/octet-stream")},
                    timeout=1800,
                )
            if r.status_code == 200:
                d = r.json()
                pid = d.get("id", "")
                print(f"  [{i:2d}/{len(files)}] {name}  ->  pid={pid}")
                results.append((name, pid, "", p))
            else:
                print(f"  [{i:2d}/{len(files)}] {name}  ->  HTTP {r.status_code} {r.text[:80]}")
                results.append((name, "", f"HTTP {r.status_code}", p))
        except Exception as e:  # noqa: BLE001
            print(f"  [{i:2d}/{len(files)}] {name}  ->  ERR {type(e).__name__}")
            results.append((name, "", str(e)[:60], p))

    print()
    ok = sum(1 for _, pid, err, _ in results if pid and not err)
    print(f"导入完成: 成功 {ok} / {len(files)}")
    print()
    print("=== 块数统计 ===")
    total = 0
    man = []
    for name, pid, err, src in results:
        if not pid or err:
            continue
        try:
            st = sess.get(f"{B}/api/projects/{pid}/stats", timeout=120).json()["stats"]
            n = st["n_blocks"]
            total += n
            print(f"  {pid}  {n:6d} 块  {name}")
            man.append({"pid": pid, "name": name, "src": src, "blocks": n})
        except Exception:  # noqa: BLE001
            print(f"  {pid}  ?       {name}")
    if manifest:
        with open(manifest, "w", encoding="utf-8") as fh:
            json.dump(man, fh, ensure_ascii=False, indent=2)
        print(f"\n清单已写入 {manifest}（{len(man)} 条）")
    print()
    print(f"合计 {total} 块")
    # 按当前实测单价估算（关思考 + batch16：约 430 入 / 345 出 每块）
    ci = total * 430 / 1e6 * 2
    co = total * 345 / 1e6 * 8
    print(f"预估成本: 输入 ¥{ci:.0f} + 输出 ¥{co:.0f} = ¥{ci+co:.0f}")
    print(f"预估耗时: {total/18/60:.0f} 分钟（按 18 块/秒）")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
