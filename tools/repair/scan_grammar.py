# -*- coding: utf-8 -*-
"""中文语病扫描：用模型逐段判定，挑出真正的语法/搭配问题。

与前面几个脚本的区别（前两次我都猜错了方向）：
  · 不是「漏译英文」（step2 的 residue）—— 那类一眼能看见，用户说不是；
  · 不是「术语漂移」（step2 的 terms）—— 用户说那个还能接受；
  · 是**中文本身写坏了**：搭配不当、成分残缺、语序混乱、关联词误用、句式杂糅、
   表意不明、重复赘余。

做法：把段落送给 DeepSeek，要求它只报「一个母语者会觉得别扭/写错」的地方，
并给出「病句原文片段 + 语病类型 + 修改建议」。宁可漏报不可误报。

用法：
    python scan_grammar.py --pid 58bfce77 --limit 300 [--from 0.3] [--to 0.7]
"""
import argparse
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import repair_common as C

API = "https://api.deepseek.com/v1/chat/completions"

SYS = """你是中文出版物的资深校对。下面给出一段中文译文的若干自然段（编号 P1、P2…）。
请只挑出**真正的中文语病**，即一个中文母语者读起来会觉得「写错了/别扭」的地方。包括：
  · 搭配不当（主谓/动宾/修饰语与中心语不搭）
  · 成分残缺（缺主语/宾语/必要的介词或中心语）
  · 语序不当（定语状语位置乱、状语后置生硬）
  · 成分赘余（重复表达、同义堆叠）
  · 结构混乱/句式杂糅（两套句式硬拼在一起）
  · 关联词误用或搭配错误
  · 指代不明、表意不明
  · 不合逻辑

**不要报**下面这些（它们不算语病）：
  · 翻译腔但语法通顺的句子
  · 用词朴素、文采一般
  · 内容本身难懂（比如作者写的哲思）
  · 人名前后不一致
  · 中英混排（另有流程处理）
  · 标点习惯差异

若某段没有问题就不要列出。**宁可漏报，不可误报** —— 误报会让后续自动改写改坏原文。

严格输出 JSON，不要任何解释文字：
{"issues":[{"p":"P3","type":"搭配不当","quote":"有问题的原文片段(20字内)","why":"为什么错(20字内)","fix":"改后的片段"}]}
若全都没有问题，输出 {"issues":[]}"""


def call(api_key, paragraphs):
    import requests
    user = "\n".join(f"P{i+1}: {t}" for i, t in enumerate(paragraphs))
    r = requests.post(API, timeout=180,
                      headers={"Authorization": f"Bearer {api_key}",
                               "Content-Type": "application/json"},
                      json={
                          "model": "deepseek-v4-flash",
                          "messages": [{"role": "system", "content": SYS},
                                       {"role": "user", "content": user}],
                          "temperature": 0,
                          "reasoning_effort": "none",
                          "response_format": {"type": "json_object"},
                      })
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", required=True)
    ap.add_argument("--limit", type=int, default=300, help="取样段落数")
    ap.add_argument("--frac0", type=float, default=0.30)
    ap.add_argument("--frac1", type=float, default=0.70)
    ap.add_argument("--batch", type=int, default=25, help="每次请求的段落数")
    args = ap.parse_args()

    s = json.load(open(os.path.join(C.TRANSLATOR_ROOT, "data", "settings.json"),
                       encoding="utf-8"))
    key = s["api_key"]

    conn = C.connect_ro(os.path.join(C.PROJ_DIR, args.pid, "state.db"))
    rows = [r for r in conn.execute(
        "SELECT id, text, translation FROM blocks "
        "WHERE translation IS NOT NULL AND translation<>'' "
        "AND length(translation) BETWEEN 30 AND 400") if re.search(r"[一-鿿]", r[2])]
    conn.close()
    a, b = int(len(rows) * args.frac0), int(len(rows) * args.frac1)
    seg = rows[a:b][: args.limit]
    print(f"pid={args.pid} 候选段 {len(rows)}，取中段 {len(seg)} 段送检\n")

    found = []
    for i in range(0, len(seg), args.batch):
        chunk = seg[i:i + args.batch]
        try:
            res = call(key, [c[2] for c in chunk])
        except Exception as e:
            print(f"  批次 {i//args.batch+1} 失败: {type(e).__name__}: {e}")
            continue
        for it in res.get("issues", []):
            n = int(re.sub(r"\D", "", it.get("p", "P0")) or 0) - 1
            if 0 <= n < len(chunk):
                found.append({**it, "bid": chunk[n][0],
                              "zh": chunk[n][2], "en": chunk[n][1]})
        print(f"  批次 {i//args.batch+1}/{(len(seg)+args.batch-1)//args.batch}"
              f" → 累计 {len(found)} 条")

    print(f"\n{'='*96}\n检出 {len(found)} 条\n{'='*96}")
    for f in found:
        print(f"\n[{f['type']}] {f.get('why','')}")
        print(f"  句: …{f.get('quote','')}…")
        print(f"  改: {f.get('fix','')}")
        print(f"  原文英文: {f['en'][:150]}")
        print(f"  段号 bid={f['bid']}")

    out = os.path.join(C.run_dir("20260921-1"), "reports", f"grammar_{args.pid}.json")
    json.dump(found, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\n→ {out}")


if __name__ == "__main__":
    main()
