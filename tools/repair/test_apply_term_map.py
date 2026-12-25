# -*- coding: utf-8 -*-
"""apply_term_map 的回归测试 —— 这是全方案唯一「一次做错就毁十万段」的函数。

重点覆盖三个真实踩过/差点踩到的场景：
  ① Skill↔Wit 互换（顺序敏感的经典反例）
  ② 子串包含（法西尔 / 法西尔王冠）
  ③ 链式映射必须被拒（否则二次命中）
运行：python test_apply_term_map.py
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repair_common import apply_term_map as A

FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"{'OK  ' if ok else 'FAIL'} {name}")
    if not ok:
        print(f"      got  = {got!r}")
        print(f"      want = {want!r}")
        FAIL.append(name)


# ① 互换：Skill 与 Wit 的译名在语料里是混用的，必须同时落位
#    症状（若逐术语顺序替换）：先跑 原智→原智(Wit) 不会坏，但若映射里含
#    Skill误译的原智→精技，则真正的 Wit 的「原智」也会被改成「精技」。
check("互换：精技/原智 各归其位",
      A("他伸出原智，用精技触碰", {"原智": "精技", "精技": "原智"}),
      "他伸出精技，用原智触碰")

# ② 子串包含：长名必须先处理
check("子串：法西尔王冠 不被截断",
      A("法西尔王冠与法西尔家族", {"法西尔": "瞻远"}),
      "瞻远王冠与瞻远家族")

# ③ 链式映射：按长度降序 + 哨兵，长键先被吃掉，短键不得对已替换区域二次命中
check("链式：长键先吃，短键不二次命中",
      A("瞻远家族", {"瞻远": "瞻远家族", "瞻远家族": "某某"}),
      "某某")
check("链式：单独的短键仍正常替换",
      A("瞻远", {"瞻远": "瞻远家族", "瞻远家族": "某某"}),
      "瞻远家族")

# ④ 恒等映射（A→A）应放行而不是误报
check("恒等映射放行", A("公鹿堡", {"公鹿堡": "公鹿堡"}), "公鹿堡")

# ⑤ 真实案例：Gotrek 三译名统一（官方名恰是少数派）
check("Gotrek 三合一",
      A("格特雷克与戈特雷克看着高崔克", {"格特雷克": "高崔克", "戈特雷克": "高崔克"}),
      "高崔克与高崔克看着高崔克")

# ⑥ 空映射 / 无命中不得改动原文
check("空映射不动原文", A("原文一字不改", {}), "原文一字不改")
check("无命中不动原文", A("原文一字不改", {"格特雷克": "高崔克"}), "原文一字不改")

# ⑦ 重叠键：新值不得被后续规则再次命中
check("新值不被二次替换",
      A("甲和乙", {"甲": "丙", "乙": "丁"}),
      "丙和丁")

print()
if FAIL:
    print(f"❌ {len(FAIL)} 项失败: {FAIL}")
    raise SystemExit(1)
print("✅ 全部通过")
