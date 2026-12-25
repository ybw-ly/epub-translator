# -*- coding: utf-8 -*-
"""译文语病复查（LLM 抽样）——跑完翻译后的自查步骤。

用法：
    C:\\py\\python.exe tools\\qa_grammar.py <pid> [pid ...] [--sample 54] [--out qa_issues.json]
    C:\\py\\python.exe tools\\qa_grammar.py <pid> --all        # 不抽样，全量复查（按 ¥0.004/块 估）

⚠️ **LLM 报出的「语病」约一半是误报**（实测：中文本来很好的句子被判搭配不当）。
   它只适合**定位可疑句**，最终判断必须人工对照原文。要真正省事，就把它的输出当候选清单过一遍。

抽样只取「源文干净」的块（无西里尔字母/乱码符号）且长度 >150 字符——源文自身是乱码时，
译文继承乱码不是译者的错，混在一起会淹没真问题。
"""
import argparse
import json
import os
import re
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJ = os.path.join(ROOT, "projects")

CYR = re.compile(r"[\u0400-\u04ff\u0370-\u03ff~^|\\{}\[\]]")

SYS = """你是中文出版的资深校对。给定英文原文与中文译文（段落一一对应），只挑中文译文的**语病**：
语法错误、搭配不当、语序生硬、成分残缺、指代不清、标点误用、错译漏译。
要求：① 不要提风格偏好、不要建议润色；② 只报你能指出具体错处的；③ 没问题就返回空数组。
只输出 JSON：{"issues":[{"id":<整数>,"type":"<语法|搭配|语序|残缺|标点|错译|漏译|冗余>",
"severity":"<高|中|低>","quote":"<译文里有问题的片段原文照抄>","why":"<为什么是语病，一句话>",
"fix":"<改后的片段>"}]}"""


def settings():
    with open(os.path.join(ROOT, "data", "settings.json"), encoding="utf-8") as f:
        return json.load(f)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pids", nargs="+")
    ap.add_argument("--sample", type=int, default=54, help="每个项目抽多少块（默认 54）")
    ap.add_argument("--all", action="store_true", help="全量复查，不抽样")
    ap.add_argument("--chunk", type=int, default=18, help="每次请求送几组")
    ap.add_argument("--out", default="qa_issues.json")
    a = ap.parse_args()

    cfg = settings()
    import requests

    sess = requests.Session()
    sess.trust_env = False
    url = (cfg.get("api_base") or "https://api.deepseek.com/v1").rstrip("/") + "/chat/completions"
    body_common = {"model": cfg.get("model", "deepseek-v4-flash"),
                   "temperature": 0, "max_tokens": 4096,
                   "response_format": {"type": "json_object"}}
    if cfg.get("reasoning_effort"):
        body_common["reasoning_effort"] = cfg["reasoning_effort"]

    result = {}
    for pid in a.pids:
        db = os.path.join(PROJ, pid, "state.db")
        if not os.path.exists(db):
            print(f"✗ 找不到项目 {pid}")
            continue
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        rows = [r for r in conn.execute(
            "SELECT id,text,translation FROM blocks WHERE COALESCE(translation,'')<>''")
            if not CYR.search(r["text"] or "") and len(r["text"] or "") > 150]
        conn.close()
        if not a.all and len(rows) > a.sample:
            step = max(1, len(rows) // a.sample)
            rows = rows[::step][:a.sample]
        print(f"{pid}: 复查 {len(rows)} 块")
        issues = []
        for i in range(0, len(rows), a.chunk):
            part = rows[i:i + a.chunk]
            user = ("以下是 %d 组原文/译文，请逐组检查译文语病：\n" % len(part)
                    + json.dumps([{"id": r["id"], "en": (r["text"] or "")[:900],
                                   "zh": (r["translation"] or "")[:900]} for r in part],
                                 ensure_ascii=False))
            body = dict(body_common)
            body["messages"] = [{"role": "system", "content": SYS},
                                {"role": "user", "content": user}]
            try:
                resp = sess.post(url, headers={"Authorization": f"Bearer {cfg['api_key']}"},
                                 json=body, timeout=300)
                issues += json.loads(
                    resp.json()["choices"][0]["message"]["content"]).get("issues", [])
            except Exception as e:  # noqa: BLE001
                print(f"  [warn] 批次 {i} 失败: {type(e).__name__}: {e}")
        result[pid] = issues
        print(f"  → 报出 {len(issues)} 处")
        for it in issues:
            print(f"  [{it.get('severity') or '?'}/{it.get('type') or '?'}] id={it.get('id')} "
                  f"「{str(it.get('quote'))[:60]}」← {str(it.get('why'))[:80]}")

    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\n明细 -> {a.out}（⚠️ 约一半是误报，需人工过一遍）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
