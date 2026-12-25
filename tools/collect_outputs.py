# -*- coding: utf-8 -*-
"""把译书项目的产出 EPUB 收集到书库对应目录的「译本」子文件夹。"""

import os
import shutil
import sys

PROJ = r"<WORKSPACE>\agentworkplace2\epub-translator\projects"
LIB = r"<DRIVE>\02-Books\电子书\奇幻科幻小说"

GOTREK = [
    ("01 Trollslayer", "13c7fcc1"),
    ("02 Skavenslayer", "88423738"),
    ("03 Daemonslayer", "7ec5e746"),
    ("04 Dragonslayer", "8eeed0ab"),
    ("05 Beastslayer", "1cd311e8"),
    ("06 Vampireslayer", "f1189a43"),
    ("07 Giantslayer", "f0a7ed0d"),
    ("08 Orcslayer", "fff09663"),
    ("09 Manslayer", "799c986a"),
    ("10 Elfslayer", "b147e663"),
    ("12 Shamanslayer", "1a338dd0"),
    ("13 Kinslayer", "3cdb95f3"),
]
CAIN = [
    ("Caves of Ice", "5036bb28"),
    ("Choose Your Enemies", "75d36da8"),
    ("Duty Calls", "5864175a"),
    ("For the Emperor", "8753293f"),
    ("The Emperor's Finest", "4aff1087"),
    ("The Greater Good", "5f84a0de"),
    ("The Last Ditch", "02dd0312"),
    ("The Traitor's Hand", "2eb63a0a"),
    ("Vainglorious", "03e5ef4a"),
]

TARGETS = [
    (GOTREK, os.path.join(LIB, "中古战锤（Warhammer Fantasy）", "Gotrek & Felix 系列", "译本")),
    (CAIN, os.path.join(LIB, "凯法斯·凯恩（Ciaphas Cain）", "译本")),
]


def main() -> int:
    total = 0
    for books, dest in TARGETS:
        os.makedirs(dest, exist_ok=True)
        print(f"=== {dest} ===")
        for name, pid in books:
            od = os.path.join(PROJ, pid, "output")
            if not os.path.isdir(od):
                print(f"  ✗ {name:26s} 无 output 目录")
                continue
            # 清掉调试期产生的 test*.epub
            for f in os.listdir(od):
                if f.startswith("test") and f.endswith(".epub"):
                    try:
                        os.remove(os.path.join(od, f))
                    except OSError:
                        pass
            epubs = [f for f in os.listdir(od) if f.endswith(".epub")]
            if not epubs:
                print(f"  ✗ {name:26s} 无产出")
                continue
            src = os.path.join(od, sorted(epubs, key=lambda p: os.path.getmtime(os.path.join(od, p)))[-1])
            shutil.copy(src, os.path.join(dest, os.path.basename(src)))
            size = os.path.getsize(src) / 1048576
            print(f"  ✓ {name:26s} {size:6.2f} MB  {os.path.basename(src)}")
            total += 1
        print()
    print(f"共归档 {total} 本")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
