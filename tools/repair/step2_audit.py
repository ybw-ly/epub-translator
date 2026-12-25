# -*- coding: utf-8 -*-
"""阶段 1：全库审计 —— 术语漂移证据 + 未译残留分类。

只读，不写任何书。产出：
    state/terms.json      跨书术语证据（含 paras/share/lift/books 四维）
    state/residue.json    残留 token 四分类
    review/terms_review.csv    供人工复核的术语表
    review/residue_review.csv  供人工复核的残留表

术语发现为什么需要 lift（富集度）：
    纯 n-gram 覆盖率排序会让 `了一`(20%)、`在我`(23%)、`的人` 这类虚词上榜，
    并把正确候选压掉（实测 Skill 的 top 候选被虚词占满）。lift = 前景覆盖率 /
    系列背景覆盖率，虚词的 lift ≈ 1，真专名的 lift 常在 10~100。
    排序必须按 lift，不能按长度或覆盖率。

用法：
    python step2_audit.py [--series 霍布] [--runid 20260921-1]
"""
import argparse
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import repair_common as C

CJK = r"一-鿿"
RE_CJK = re.compile(f"[{CJK}]")
RE_CAP = re.compile(r"\b[A-Z][a-z]{2,}\b")
RE_LATIN = re.compile(r"\b[A-Za-z][A-Za-z'\-]{2,}\b")
RE_ROMAN = re.compile(r"^[IVXLCivxlc]+$")

NG_LENS = (2, 3, 4)
BG_SAMPLE_EVERY = 5          # 背景分布抽样步长（只为拿基线率，不必全量）
MIN_TERM_FREQ = 12           # 系列内出现段数下限
MIN_CAND_SHARE = 0.10
MIN_CAND_COUNT = 5
MIN_LIFT = 3.0
# 只把 lift ≥ 此值的候选当「真译名」。低频虚词或同段串进来的高频词（王子/城堡/母亲）
# lift 都在 10 以下；专名动辄 30~100。这样「本来就没有漂移」的词会自动落榜，
# 而不是带着一堆噪声挤进人审表。
MIN_LIFT_FINAL = 12.0

# 句首词/功能词：不做术语候选
STOP = set("""The This That There These Those They Them Their Then Than When Where What
Which While With Without Would Will Was Were Have Has Had Her His Him She He It Its
But And For Not You Your Our One Two Three Now Here Some Such Only Even Just Like
After Before Because Since Though Although About Above Into Over Under Again More
Most Much Many Very Well Still Both Each Other Others Same Own Been Being Are
Chapter Part Book Yes No Oh Ah Well Come Go Get Got Look Said Say Says Went
Lord Lady King Queen Prince Princess Sir Master Mistress Father Mother Son Daughter
Brother Sister Man Woman Boy Girl Child People Thing Things Time Times Day Days
Night Nights Way Ways Hand Hands Eyes Head Heart Good Great Little Old New Long
God Gods War Death Life World Home House City Town Ship Water Fire Light Dark
""".split())

# 版权页/前后附页里合法的拉丁串
METADATA_TOK = set("""PDF ISBN ISSN Library Libraries Games Game Workshop Aconyte
Project Gutenberg PMLA Ltd Limited Inc LLC Corp Press University Oxford Cambridge
York New Simon Schuster Penguin Random House Harper Collins Tor Macmillan
Black Library Warhammer www http https com org net uk cn CAT ePub MOBI""".split())

# 明显的非英语词（法/意/拉丁）——学术书引文，不能翻
FOREIGN_TOK = set("""est che non qui que les une des dans son pas tout bien pour homme
femme temps fait dit comme plus tres avec sans sur par cette leur nous vous ils
melos dianoia fabula mythos nummos modio metitur erat fuit hic haec hoc quid quod
de la el los las del y en es por para con una uno como mas pero muy se su
der die das und ist nicht ich er sie es mit von zu den dem des ein eine
""".split())


def is_cjk(ch):
    return "一" <= ch <= "鿿"


# 黏着字：中文里会贴在词前后但不属于词本身的字。
# 不剥掉的话，`Chade` 的头号候选会变成「切德的」、`Skill` 会变成「的精技」「用精技」。
GLUE = ("的了着地得和与及在是把被就也都而或有一个某这那其之所到从对向给为以于又还只更最"
        "用让使会能要想说道则即便")
# 头衔/职业类：是普通名词，统一译名没有意义（Satrap 既可译「总督」也可音译「萨特莱普」，
# 两种都是对的）。不做「净化」，只标成 common 排除出自动替换。
COMMON_NOUN = set("""Satrap Satraps Trader Traders Merchant Merchants Slave Slaves Captain
Captain Duke Duchess Count Countess Baron Baroness Priest Priests Wizard Wizards
Soldier Soldiers Guard Guards Servant Servants Smith Baker Farmer Hunter Fisher
Sailor Pirate Thief Assassin Elder Elders Council Councillor Councillors
Uncle Aunt Cousin Nephew Niece Stranger Neighbor Neighbour Guest Host Servant
Chancellor Admiral General Colonel Major Sergeant Commander Officer
Forest River Mountain Valley Hill Road Path Bridge Tower Gate Castle Wall
Council Guild Company Family Blood Night Day Winter Summer Spring Autumn
""".split())


def core(g):
    """剥掉首尾黏着字。"""
    s = g
    while s and s[0] in GLUE:
        s = s[1:]
    while s and s[-1] in GLUE:
        s = s[:-1]
    return s


def ngrams_of(text):
    """取「去黏着字后的核」。只对核做候选 —— 对原始 n-gram 做候选会把
    「切德的」「的精技」这类当独立译名，且子串去重会错误地偏好带黏着字的更长形式。"""
    out = set()
    n = len(text)
    for L in NG_LENS:
        for i in range(n - L + 1):
            g = text[i:i + L]
            if not (is_cjk(g[0]) and is_cjk(g[-1])):
                continue
            c = core(g)
            if len(c) >= 2:
                out.add(c)
    return out


def mid_sentence_caps(text):
    out = []
    for m in RE_CAP.finditer(text):
        s = m.start()
        j = s - 1
        while j >= 0 and text[j] in " \t":
            j -= 1
        if j < 0 or text[j] in ".!?;:\n":
            continue
        out.append(m.group(0))
    return out


def load_series_pairs(entries):
    """读一个系列的全部对齐语料。返回 [(pid, bid, en, zh)]。"""
    import sqlite3
    rows = []
    for e in entries:
        db = os.path.join(C.PROJ_DIR, e["pid"], "state.db")
        conn = C.connect_ro(db)
        try:
            for bid, en, zh in conn.execute(
                "SELECT id, text, translation FROM blocks "
                "WHERE translation IS NOT NULL AND translation<>'' "
                "AND text IS NOT NULL AND text<>''"
            ):
                rows.append((e["pid"], bid, en, zh))
        finally:
            conn.close()
    return rows


def audit_terms(entries, series):
    rows = load_series_pairs(entries)
    if not rows:
        return [], 0
    print(f"    对齐段 {len(rows)}")

    # 背景 n-gram 文档频率（抽样，用于 lift 基线）
    bg = Counter()
    bg_n = 0
    for i in range(0, len(rows), BG_SAMPLE_EVERY):
        bg_n += 1
        for g in ngrams_of(rows[i][3]):
            bg[g] += 1

    term_idx = defaultdict(list)          # term -> [row_idx]
    for i, (_pid, _bid, en, _zh) in enumerate(rows):
        for t in set(mid_sentence_caps(en)):
            if t in STOP:
                continue
            term_idx[t].append(i)

    # 该词在原文里是否也以小写形式出现 —— 是则多半是普通名词，不是专名。
    # （Satrap→总督、Trader、Rain、Six 这类统一译名没有意义；而 Thick 既是
    #  Hobb 里的角色名、也是普通形容词，靠这个判据能自动识别出来。）
    # 抽样即可：%s
    lower_hits = Counter()
    for i in range(0, len(rows), 3):
        for m in re.finditer(r"\b[a-z][a-z'\-]{2,}\b", rows[i][2]):
            w = m.group(0)
            lower_hits[w] = lower_hits.get(w, 0) + 1

    out = []
    for term, idxs in term_idx.items():
        if len(idxs) < MIN_TERM_FREQ:
            continue
        n = len(idxs)
        fg = Counter()
        for i in idxs:
            for g in ngrams_of(rows[i][3]):
                fg[g] += 1
        cands = []
        for g, c in fg.items():
            if c < MIN_CAND_COUNT:
                continue
            share = c / n
            if share < MIN_CAND_SHARE:
                continue
            base = bg.get(g, 0) / max(bg_n, 1)
            lift = share / base if base > 0 else 999.0
            if lift < MIN_LIFT:
                continue
            cands.append((g, c, share, lift))
        # 去切片候选。不能用「A 是 B 的子串」这种一对一规则：
        #   ① 顺序无关 —— `温特`(100%) 与 `温特罗`(99%) 覆盖率几乎相同，谁先排序谁赢，
        #      等于随机丢一半；
        #   ② 要看**并集** —— `西娅`(96%) 是 `阿尔西娅`(44%)、`艾尔西娅`(32%)、
        #      `奥西娅`(19%) 的共同切片，任何单个长形式都解释不了它，但三者并集可以。
        # 规则：A 的命中段落若能被「所有含 A 的更长的候选」的并集覆盖 ≥85%，A 就只是切片。
        pset = {}
        for g, c, share, lift in cands:
            pset[g] = {i for i in idxs if g in rows[i][3]}
        supers = {g: [h for h, *_ in cands if h != g and g in h] for g, *_ in cands}
        keep = []
        for g, c, share, lift in cands:
            cov = set()
            for h in supers[g]:
                cov |= pset.get(h, set())
            if pset[g] and len(cov & pset[g]) >= 0.85 * len(pset[g]):
                continue
            keep.append([g, c, share, lift])
        keep = [k for k in keep if k[3] >= MIN_LIFT_FINAL]
        keep.sort(key=lambda x: -x[3])
        if not keep:
            continue

        # 每个候选出现在几本书里 —— 决定风险的关键维度
        # （少数派只出现在 1 本书 = 单本笔误，规范化的风险低；
        #   少数派出现在多本书 = 两套译法在竞争，必须人审。）
        books_of = {}
        for g, _c, _sh, _lf in keep:
            seen = set()
            for i in idxs:
                if g in rows[i][3]:
                    seen.add(rows[i][0])
            books_of[g] = sorted(seen)

        if len(keep) < 2:
            continue          # 只有一个译名 → 无漂移，不入表

        # 专名 / 普通名词判据：该词在原文里也以小写形式大量出现 → 多半是普通名词
        # （Satrap→总督、Trader、Rain、Six 统一译名无意义）。抽样了 1/3，故 ×3 还原量级。
        n_lower = lower_hits.get(term.lower(), 0) * 3
        # 原文里该词大小写混杂：小写占比高说明它主要在当普通词用
        lower_ratio = n_lower / max(n_lower + n, 1)
        kind = "common" if (lower_ratio > 0.20 or term in COMMON_NOUN) else "proper"

        out.append({
            "term": term,
            "series": series,
            "kind": kind,
            "lower_ratio": round(lower_ratio, 3),
            "paras": n,
            "candidates": [
                {"zh": g, "paras": v[0], "share": round(v[1], 4),
                 "lift": round(v[2], 1), "books": len(books_of[g])}
                for g, v in [(k[0], (k[1], k[2], k[3])) for k in keep[:6]]
            ],
        })
    out.sort(key=lambda r: -r["paras"])
    return out, len(rows)


# ---------------- 残留分类 ----------------
def classify_residue(entries):
    import sqlite3
    per_book = []
    for e in entries:
        db = os.path.join(C.PROJ_DIR, e["pid"], "state.db")
        conn = C.connect_ro(db)
        try:
            recs = list(conn.execute(
                "SELECT id, path, translation FROM blocks "
                "WHERE translation IS NOT NULL AND translation<>''"
            ))
        finally:
            conn.close()
        buckets = defaultdict(list)
        for bid, path, zh in recs:
            if not RE_CJK.search(zh):
                continue
            latin = sum(1 for ch in zh if ch.isascii() and ch.isalpha())
            ratio = latin / max(len(zh), 1)
            front = bool(re.search(r"(copyright|fb2info|about|annotation|colophon|titlepage|dedicat)",
                                   (path or ""), re.I))
            for m in RE_LATIN.finditer(zh):
                w = m.group(0)
                if RE_ROMAN.match(w):
                    buckets["roman"].append((bid, w, zh))
                elif w in METADATA_TOK or (front and w[0].isupper()):
                    buckets["metadata"].append((bid, w, zh))
                elif ratio > 0.25 or w.lower() in FOREIGN_TOK:
                    buckets["foreign_quote"].append((bid, w, zh))
                else:
                    buckets["miss_word"].append((bid, w, zh))
        per_book.append({
            "pid": e["pid"], "book": e["book"], "series": e["series"],
            "archive": e["archive"],
            **{k: {"n": len(v),
                   "tokens": sorted({w for _b, w, _z in v})[:400]}
               for k, v in buckets.items()},
        })
    return per_book


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runid", default="20260921-1")
    ap.add_argument("--series", default="", help="只处理 series 路径含该子串的（用于试点）")
    ap.add_argument("--skip-residue", action="store_true")
    args = ap.parse_args()

    base = C.run_dir(args.runid)
    mp = os.path.join(base, "state", "repair_map.json")
    with open(mp, encoding="utf-8") as f:
        entries = [e for e in json.load(f)["entries"] if not e["skip"]]

    by_series = defaultdict(list)
    for e in entries:
        by_series[e["series"]].append(e)
    if args.series:
        by_series = {s: v for s, v in by_series.items() if args.series in s}
    print(f"待审计 {sum(len(v) for v in by_series.values())} 本 / {len(by_series)} 个系列\n")

    all_terms = []
    for series, es in sorted(by_series.items(), key=lambda x: -len(x[1])):
        print(f"[{series}] {len(es)} 本")
        terms, npairs = audit_terms(es, series)
        all_terms.extend(terms)
        n_drift = sum(1 for t in terms if len(t["candidates"]) >= 2)
        print(f"    可疑术语 {n_drift} 个")

    all_terms.sort(key=lambda r: -r["paras"])
    with open(os.path.join(base, "state", "terms.json"), "w", encoding="utf-8") as f:
        json.dump(all_terms, f, ensure_ascii=False, indent=1)

    with open(os.path.join(base, "review", "terms_review.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["系列", "英文术语", "段落数", "候选译名", "占该术语段落比例",
                    "lift", "涉及书数", "人工定名(填写)", "备注"])
        for t in all_terms:
            for i, c in enumerate(t["candidates"]):
                w.writerow([t["series"], t["term"] if i == 0 else "", t["paras"] if i == 0 else "",
                            c["zh"], f"{c['share']:.1%}", c["lift"], c["books"],
                            "", ""])

    print(f"\n可疑术语合计 {len(all_terms)} 个 → state/terms.json + review/terms_review.csv")

    if not args.skip_residue:
        print("\n=== 残留分类 ===")
        rows = classify_residue([e for s, v in by_series.items() for e in v])
        with open(os.path.join(base, "state", "residue.json"), "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
        tot = Counter()
        for r in rows:
            for k in ("metadata", "foreign_quote", "roman", "miss_word"):
                tot[k] += r.get(k, {}).get("n", 0)
        print("  全库分类计数：", dict(tot))
        with open(os.path.join(base, "review", "residue_review.csv"), "w",
                  encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["系列", "书名", "pid", "类别", "次数", "token 样例"])
            for r in sorted(rows, key=lambda x: -x.get("miss_word", {}).get("n", 0)):
                for k in ("miss_word", "metadata", "foreign_quote", "roman"):
                    v = r.get(k) or {}
                    if v.get("n"):
                        w.writerow([r["series"], r["book"], r["pid"], k, v["n"],
                                    ", ".join(v["tokens"][:25])])
        print("  → state/residue.json + review/residue_review.csv")


if __name__ == "__main__":
    main()
