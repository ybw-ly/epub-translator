# -*- coding: utf-8 -*-
"""批量翻译前的**源文本质量扫描** —— 花钱之前先跑这个。

来历：2026-09-15 翻战锤两系列时，直接开跑等于拿钱买垃圾。扫描拦下 3 本坏源：
  · Cain's Last Stand.pdf / Death or Glory.pdf —— 扫描版且文本层乱码，
    2.6 万个控制字符，提取出 `!!"!#$%&` 之类
  · Zombieslayer.epub —— 编码损坏，66 万字符被解析成 29 个块（均长 2.1 万字符），
    且 Felix→Fblix 字符错位
那次是临时脚本且没保存，这里固化成工具。

判据（都是"翻译前就能看出来"的）：
  ① 控制字符：正文里不该有 ord<32 的字符（**必须排除 \\t\\n\\r**——第一版没排除，
     把换行当可疑字符误报了两本）
  ② U+FFFD 替换符：编码损坏的铁证
  ③ 块均长过大：段落结构丢失（整章塞进一个块），正常小说约 200~400 字符/块
  ④ 超长块：单块 >5000 字符，翻译时会被拆或截断
  ⑤ 乱码密度：非字母数字符号占比过高 / 连续符号串，典型的坏文本层

用法：
    C:\\py\\python.exe tools\\scan_quality.py <pid> [<pid> ...]
    C:\\py\\python.exe tools\\scan_quality.py --all-pending   # 扫所有未翻译项目
退出码：0=全部通过，1=有书需人工复核
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJ = os.path.join(ROOT, "projects")

# 判定阈值
CTRL_MAX = 20            # 控制字符（排除 \t\n\r）超过即可疑
FFFD_MAX = 10            # 替换符
AVG_LEN_MAX = 1500       # 块均长上限（正常小说 200~400）
AVG_LEN_MIN = 80         # 块均长下限——分块失败的信号，见下
LONG_BLOCK = 5000        # 单块长度上限
SYMBOL_RATIO_MAX = 0.35  # 非字母数字占比上限

_ALLOWED_CTRL = {9, 10, 13}
_JUNK_RUN = re.compile(r'[!"#$%&()*+,./:;<=>?@\[\\\]^_`{|}~]{6,}')


def scan_project(pid: str) -> tuple[str, list[str], dict]:
    """返回 (判定, 问题列表, 统计)。判定 ∈ OK / 复核 / 跳过"""
    db = os.path.join(PROJ, pid, "state.db")
    if not os.path.isfile(db):
        return "跳过", ["无 state.db"], {}
    c = sqlite3.connect(db)
    try:
        title = (c.execute("SELECT value FROM meta WHERE key='title'").fetchone() or ["?"])[0]
        rows = c.execute("SELECT text FROM blocks WHERE kind='elem'").fetchall()
    finally:
        c.close()

    texts = [r[0] or "" for r in rows]
    n = len(texts)
    if n == 0:
        return "跳过", ["无文本块（可能是纯图片书，需走 OCR）"], {"title": title, "n": 0}

    total_chars = sum(len(t) for t in texts)
    avg = total_chars / n
    ctrl = sum(1 for t in texts for ch in t if ord(ch) < 32 and ord(ch) not in _ALLOWED_CTRL)
    fffd = sum(t.count("\ufffd") for t in texts)
    longs = sum(1 for t in texts if len(t) > LONG_BLOCK)
    nonalnum = sum(1 for t in texts for ch in t if not ch.isalnum() and not ch.isspace())
    sym_ratio = nonalnum / total_chars if total_chars else 0
    junk = sum(len(m.group(0)) for t in texts for m in _JUNK_RUN.finditer(t))

    stat = {"title": title, "n": n, "chars": total_chars, "avg": avg,
            "ctrl": ctrl, "fffd": fffd, "longs": longs,
            "sym_ratio": sym_ratio, "junk": junk}

    problems = []
    if ctrl > CTRL_MAX:
        problems.append(f"控制字符 {ctrl} 个（阈值 {CTRL_MAX}）——文本层是字形码/乱码")
    if fffd > FFFD_MAX:
        problems.append(f"U+FFFD 替换符 {fffd} 个（阈值 {FFFD_MAX}）——编码损坏")
    if avg > AVG_LEN_MAX:
        problems.append(f"块均长 {avg:.0f} 字符（阈值 {AVG_LEN_MAX}）——段落结构丢失")
    if 0 < avg < AVG_LEN_MIN:
        # 均长过小＝分块太碎。PDF 尤其常见：版面「每行一个词」时行→段合并会失效，
        # 每块只剩几个词——译文丢掉句子上下文，块数还暴涨、白花几倍的钱
        # （实测《圣林》曾切成均长 13 字符、17,512 块）。
        problems.append(f"块均长仅 {avg:.0f} 字符（下限 {AVG_LEN_MIN}）"
                        f"——分块偏碎。确认是不是 PDF 版面被切成了半行/一个词一块")
    if longs:
        problems.append(f"{longs} 个块 >{LONG_BLOCK} 字符——翻译会被拆或截断")
    if sym_ratio > SYMBOL_RATIO_MAX:
        problems.append(f"非字母数字占比 {sym_ratio:.0%}（阈值 {SYMBOL_RATIO_MAX:.0%}）——疑似乱码")
    if junk:
        problems.append(f"连续符号串 {junk} 字符——疑似乱码")

    hard = ctrl > CTRL_MAX or fffd > FFFD_MAX or sym_ratio > SYMBOL_RATIO_MAX or junk > 500
    return ("跳过" if hard else ("复核" if problems else "OK")), problems, stat


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--all-pending" in sys.argv:
        args = []
        for d in sorted(os.listdir(PROJ)):
            db = os.path.join(PROJ, d, "state.db")
            if not os.path.isfile(db):
                continue
            try:
                c = sqlite3.connect(db)
                tot = c.execute("SELECT COUNT(*) FROM blocks WHERE kind='elem'").fetchone()[0]
                done = c.execute("SELECT COUNT(*) FROM blocks WHERE kind='elem' "
                                 "AND status IN ('done','confirmed')").fetchone()[0]
                c.close()
                if done < tot:
                    args.append(d)
            except Exception:
                pass
    if not args:
        print(__doc__)
        return 2

    print(f"源文本质量扫描：{len(args)} 个项目\n")
    bad = []
    review = []
    total_chars = 0
    for pid in args:
        verdict, problems, st = scan_project(pid)
        mark = {"OK": "✓", "复核": "⚠", "跳过": "✗"}[verdict]
        if st:
            print(f"{mark} [{verdict}] {pid}  {st['title'][:40]}")
            print(f"     块 {st['n']:5d} | 字符 {st['chars']:8d} | 均长 {st['avg']:6.0f} | "
                  f"控制字符 {st['ctrl']:5d} | U+FFFD {st['fffd']:4d} | 符号占比 {st['sym_ratio']:.0%}")
            total_chars += st["chars"]
        for p in problems:
            print(f"     · {p}")
        print()
        if verdict == "跳过":
            bad.append((pid, st.get("title", pid), problems))
        elif verdict == "复核":
            review.append((pid, st.get("title", pid), problems))

    print("=" * 66)
    print(f"合计约 {total_chars:,} 字符")
    if bad:
        print(f"\n⚠ 建议跳过的 {len(bad)} 本（翻译它们等于花钱买垃圾）：")
        for pid, title, probs in bad:
            print(f"   ✗ {title}  ({pid})")
            for p in probs:
                print(f"       {p}")
    if review:
        # 复核项不阻塞，但必须显式列出来——否则"全部通过"会盖掉它们
        print(f"\n⚠ 需人工确认的 {len(review)} 本：")
        for pid, title, probs in review:
            print(f"   ⚠ {title}  ({pid})")
            for p in probs:
                print(f"       {p}")
    if bad or review:
        print(f"\n结论：{len(bad)} 本建议跳过、{len(review)} 本需确认。"
              f"确认无误的部分可以开跑。")
        return 1
    print("\n全部通过，可以开跑。")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
