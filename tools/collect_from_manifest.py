# -*- coding: utf-8 -*-
"""按 manifest 把译书产出归档到「源文件所在目录\译本\」。

用法：
    C:\\py\\python.exe tools\\collect_from_manifest.py [--dry] [--manifest <json> ...]

不带 --manifest 时用同目录下的 translate_manifest.json；可以给多份清单。
"""

import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile

PROJ = r"<WORKSPACE>\agentworkplace2\epub-translator\projects"
MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "translate_manifest.json")

# 源文件名里的下载站后缀，归档时要剥掉
JUNK = re.compile(
    r"\s*[\(\[]\s*(?:z-?library[^)\]]*|1lib[^)\]]*|z-lib[^)\]]*|libgen[^)\]]*|"
    r"hobb[, ]+robin|robin hobb|author unknown|etc\.?)\s*[\)\]]",
    re.I,
)


def clean_name(src: str) -> str:
    """由源文件名推出归档用的书名。

    用源文件名而不是构建产物自带的 OPF 标题——OPF 标题经常是脏的
    （"Book 13 - Small Gods"、"Blade Itself" 丢了冠词、"_ fantasy" 之类的
    出版商内部串），而且按源文件名才能和同目录下的英文原书一一对上。
    """
    base = os.path.splitext(os.path.basename(src))[0]
    prev = None
    while prev != base:                      # 重复剥，处理多层括号
        prev = base
        base = JUNK.sub("", base).strip()
    return re.sub(r"\s{2,}", " ", base).strip(" -_,")


def newest_output(pid):
    od = os.path.join(PROJ, pid, "output")
    if not os.path.isdir(od):
        return None
    eps = [f for f in os.listdir(od)
           if f.endswith(".epub") and not f.startswith("test")]
    if not eps:
        return None
    return os.path.join(od, max(eps, key=lambda f: os.path.getmtime(os.path.join(od, f))))


def translated_ratio(pid):
    """返回 (已译块数, 总块数)。构建是独立动作，没翻译的项目也能构建出空书，
    所以归档前必须回查数据库——否则会把整本原文/空文件当成译文归档。"""
    db = os.path.join(PROJ, pid, "state.db")
    if not os.path.exists(db):
        return 0, 0
    tmp = os.path.join(tempfile.gettempdir(), "collect_chk.db")
    try:
        shutil.copy2(db, tmp)
        con = sqlite3.connect(tmp)
        n_done = con.execute("select count(*) from blocks where status='done'").fetchone()[0]
        n_all = con.execute("select count(*) from blocks where kind!='img'").fetchone()[0]
        con.close()
        return n_done, n_all
    except Exception:
        return 0, 0


def main() -> int:
    argv = sys.argv[1:]
    dry = "--dry" in argv
    mfs = []
    for i, a in enumerate(argv):
        if a == "--manifest" and i + 1 < len(argv):
            mfs.append(argv[i + 1])
    if not mfs:
        mfs = [MANIFEST]

    man = []
    for mf in mfs:
        if not os.path.exists(mf):
            print(f"  [skip] 清单不存在: {mf}")
            continue
        with open(mf, encoding="utf-8") as fh:
            man.extend(json.load(fh))
        print(f"  已载入清单 {os.path.basename(mf)}（{len(man)} 条累计）")
    print()

    ok = skip = 0
    for it in man:
        name, src = it["name"], it["src"]
        out = newest_output(it["pid"])
        if not out:
            print(f"  ✗ 无产出  {name[:64]}")
            skip += 1
            continue
        n_done, n_all = translated_ratio(it["pid"])
        if n_all and n_done / n_all < 0.5:
            print(f"  ✗ 未翻译（{n_done}/{n_all} 块）跳过  {name[:56]}")
            skip += 1
            continue
        dest_dir = os.path.join(os.path.dirname(src), "译本")
        dest = os.path.join(dest_dir, clean_name(src) + "（译文）.epub")
        if dry:
            print(f"  [dry] {name[:44]:46s} -> {os.path.basename(dest)}")
            ok += 1
            continue
        os.makedirs(dest_dir, exist_ok=True)
        shutil.copy(out, dest)
        print(f"  ✓ {os.path.getsize(out)/1048576:6.2f} MB  {os.path.basename(dest)[:60]:62s} -> {dest_dir}")
        ok += 1

    print(f"\n归档 {ok} 本，无产出 {skip} 本" + ("（干跑）" if dry else ""))
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
