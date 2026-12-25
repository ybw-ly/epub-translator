# -*- coding: utf-8 -*-
"""烧余额跑完之后自动收尾：等所有项目停跑 → 构建 EPUB → 按清单归档到各书源目录的「译本\」。

跑完翻译只是块状态变 done，**不会自动生成 epub**，必须显式 build（免费）。
构建后调用现成的 collect_from_manifest.py 做归档（它自带「未翻译就跳过」的闸）。

用法：
    C:\\py\\python.exe -u tools\\post_burn.py <candidates.json> [--no-collect]
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

B = "http://127.0.0.1:8766"
PY = r"C:\py\python.exe"
CWD = r"<WORKSPACE>\agentworkplace2\epub-translator"
TOL = 3


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def post(path, timeout=1800):
    req = urllib.request.Request(B + path, data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read(400).decode("utf-8", "replace")


def stats(pid):
    d = json.loads(urllib.request.urlopen(f"{B}/api/projects/{pid}/stats", timeout=60).read().decode())
    st = d["stats"]
    rem = (st["n_blocks"] - (st.get("n_img") or 0)) - st["n_done"]
    return st, rem, bool(d.get("running"))


def main():
    cand = json.load(open(sys.argv[1], encoding="utf-8"))
    no_collect = "--no-collect" in sys.argv
    pids = [c["pid"] for c in cand]

    log(f"待收尾 {len(pids)} 本，先等跑道清空…")
    quiet = 0
    while quiet < 6:
        running = 0
        for pid in pids:
            try:
                if stats(pid)[2]:
                    running += 1
            except Exception:  # noqa: BLE001
                pass
        quiet = quiet + 1 if running == 0 else 0
        log(f"    在跑 {running}，静默计数 {quiet}/6")
        time.sleep(60)

    built = []
    for c in cand:
        pid = c["pid"]
        try:
            st, rem, _ = stats(pid)
        except Exception as e:  # noqa: BLE001
            log(f"  {pid} 取状态失败 {type(e).__name__}")
            continue
        if rem > TOL:
            log(f"  跳过 {pid}（还差 {rem} 正文块）{c['name'][:40]}")
            continue
        try:
            code, body = post(f"/api/projects/{pid}/build")
            log(f"  构建 {pid} -> {code} {body[:80]}")
            if code == 200:
                built.append(c)
        except Exception as e:  # noqa: BLE001
            log(f"  构建 {pid} 失败 {type(e).__name__}: {str(e)[:80]}")

    log(f"构建完成 {len(built)}/{len(cand)}")
    man = os.path.join(CWD, "tools", "translate_manifest_built.json")
    json.dump(built, open(man, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    log(f"清单写入 {man}")

    if built and not no_collect:
        log("开始归档（先 dry）")
        subprocess.run([PY, "-u", "tools/collect_from_manifest.py", "--dry", "--manifest", man], cwd=CWD)
        log("归档（实做）")
        subprocess.run([PY, "-u", "tools/collect_from_manifest.py", "--manifest", man], cwd=CWD)
    log("收尾结束。")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    main()
