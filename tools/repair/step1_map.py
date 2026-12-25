# -*- coding: utf-8 -*-
"""阶段 0：冻结「项目 pid ↔ 书库归档文件」的映射。

为什么必须冻结成常量：
  ① 有 5 本无法自动匹配（2 条 src_name 编号互换、2 条标题前缀后加、1 条中间括号
     不是下载站垃圾），模糊匹配会静默配错书；
  ② 归档文件名里的系列编号（`01 - ` / `S1 - ` / `12 `）是 manifest 写完之后人工加的，
     与 src_name 里的编号不一致 —— 绝不能用 clean_name(src) 重新推导，否则会生成
     编号互换的第 2 份文件；
  ③ 归档是裸覆盖无备份，配错一次就是写错书。

用法：
    python step1_map.py [--runid 20260921-1] [--dry]

产出 repair/<runid>/state/repair_map.json
"""
import argparse
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import repair_common as C

# ---- 人工 override：自动匹配失败或会配错的，冻结在这里 --------------------------
# 键 = 归档文件的绝对路径，值 = pid。每条附 reason，便于日后复核。
OVERRIDES = {
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\中古战锤（Warhammer Fantasy）\Gotrek & Felix 系列\译本\11 Shamanslayer（译文）.epub":
        ("1a338dd0", "项目 src_name 写的是 '12 Shamanslayer.epub'，编号与书库相反"),
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\中古战锤（Warhammer Fantasy）\Gotrek & Felix 系列\译本\12 Zombieslayer（译文）.epub":
        ("54a03d9a", "项目 src_name 写的是 '11 Zombieslayer.epub'，编号与书库相反"),
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\凯法斯·凯恩（Ciaphas Cain）\译本\02 - Emperor's Finest（译文）.epub":
        ("4aff1087", "源文件名带冠词：'The Emperor's Finest.epub'"),
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\凯法斯·凯恩（Ciaphas Cain）\译本\08 - Ciaphas Cain_ Choose Your Enemies（译文）.epub":
        ("75d36da8", "源文件名为 'Choose Your Enemies.epub'，'Ciaphas Cain_' 前缀是后加的"),
    r"<DRIVE>\02-Books\电子书\奇幻科幻小说\阿卡姆恐怖（Arkham Horror）\译本\Ire of the Void（译文）.epub":
        ("7496fdde", "src_name 为 'Ire of the Void (Arkham Horror 9.4) (Richard Lee Byers) (Z-Library).epub'，"
                     "中间括号不是下载站垃圾后缀，不能被剥掉"),
}

# 本项目不处理（用户决定跳过）
SKIP_PIDS = {
    "191bb1bb",  # 01 - Death or Glory     被 fix_translation_layout 加工过
    "cb1605a0",  # 11 - Cain's Last Stand  同上
    "54a03d9a",  # 12 Zombieslayer         同上（注意：它同时也在 OVERRIDES 里，跳过优先）
}


def build_index():
    """归档文件 key → [路径]；同时记录歧义。"""
    idx = {}
    for p in C.iter_archived_books():
        base = os.path.basename(p)
        k = C.norm_key(base)
        idx.setdefault(k, []).append(p)
    return idx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runid", default="20260921-1")
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    base = C.ensure_run_tree(args.runid)
    print(f"runid = {args.runid}\n产出目录 = {base}\n")

    archived = C.iter_archived_books()
    print(f"书库 `译本/*.epub` 共 {len(archived)} 本")

    # 项目侧：pid → 归一化 key
    proj_by_key = {}
    proj_meta = {}
    dup_keys = {}
    n_proj = 0
    # 门槛刻意压低：本步骤靠「归一化 key 精确匹配」配对，不靠块数筛成品。
    # （On Imagination 只有 124 个已译块，用 500 的门槛会把它挡掉。）
    for pid, meta in C.iter_projects(min_blocks=50):
        n_proj += 1
        proj_meta[pid] = meta
        src = os.path.basename(meta.get("src_name") or "")
        k = C.norm_key(src)
        if not k:
            continue
        proj_by_key.setdefault(k, []).append(pid)
        if len(proj_by_key[k]) > 1:
            dup_keys[k] = proj_by_key[k]
    print(f"已成品的翻译项目 {n_proj} 个；归一化 key 撞车的 {len(dup_keys)} 组")

    arch_by_key = build_index()
    arch_dup = {k: v for k, v in arch_by_key.items() if len(v) > 1}
    if arch_dup:
        print(f"⚠ 归档文件名归一化后撞车 {len(arch_dup)} 组（需人工 override）：")
        for k, v in arch_dup.items():
            print(f"    {k!r}: {[os.path.basename(x) for x in v]}")

    auto, manual, ambiguous, missing = [], [], [], []
    used_pids = set()
    for apath in archived:
        pid = None
        if apath in OVERRIDES:
            pid, reason = OVERRIDES[apath]
            manual.append({"archive": apath, "pid": pid, "reason": reason})
        else:
            k = C.norm_key(os.path.basename(apath))
            cands = [p for p in proj_by_key.get(k, []) if p not in used_pids]
            if len(cands) == 1:
                pid = cands[0]
                auto.append({"archive": apath, "pid": pid})
            elif len(cands) == 0:
                missing.append({"archive": apath, "key": k})
                continue
            else:
                ambiguous.append({"archive": apath, "key": k, "cands": cands})
                continue
        used_pids.add(pid)

    print(f"\n自动匹配 {len(auto)} 本 | 人工 override {len(manual)} 本 | "
          f"匹配失败 {len(missing)} 本 | 有歧义 {len(ambiguous)} 本")

    if missing:
        print("\n=== 匹配失败（需要补 override）===")
        for m in missing:
            print(f"  {m['archive']}\n      key={m['key']!r}")
    if ambiguous:
        print("\n=== 有歧义（需人工指定）===")
        for a in ambiguous:
            print(f"  {a['archive']}\n      key={a['key']!r} 候选={a['cands']}")

    # 组装最终映射
    entries = []
    for item in auto + manual:
        apath, pid = item["archive"], item["pid"]
        meta = proj_meta.get(pid, {})
        skip = pid in SKIP_PIDS
        entries.append({
            "pid": pid,
            "archive": apath,
            "series": C.series_key(apath),
            "book": os.path.basename(apath)[: -len("（译文）.epub")]
                    if apath.endswith("（译文）.epub") else os.path.basename(apath),
            "fmt": meta.get("fmt", ""),
            "src_name": meta.get("src_name", ""),
            "title": meta.get("title", ""),
            "ncx_path": meta.get("ncx_path", ""),
            "src_lang": meta.get("src_lang", ""),
            "tgt_lang": meta.get("tgt_lang", ""),
            "blocks_done": meta.get("_done", 0),
            "match": "override" if "reason" in item else "auto",
            "skip": skip,
            "skip_reason": "被 fix_translation_layout 二次加工过（用户决定本轮跳过）" if skip else "",
            "sha256_archive": "" if args.dry else C.sha256_file(apath),
        })
    entries.sort(key=lambda e: (e["series"], e["book"]))

    work = [e for e in entries if not e["skip"]]
    print(f"\n映射完成：共 {len(entries)} 条（{len(entries)-len(work)} 条标记跳过，"
          f"实际处理 {len(work)} 条）")

    by_series = {}
    for e in work:
        by_series.setdefault(e["series"], []).append(e)
    print(f"系列数 {len(by_series)}：")
    for s, es in sorted(by_series.items(), key=lambda x: -len(x[1])):
        fmts = {}
        for e in es:
            fmts[e["fmt"]] = fmts.get(e["fmt"], 0) + 1
        print(f"  {len(es):3d} 本 [{', '.join(f'{k}×{v}' for k, v in fmts.items())}]  {s}")

    out = os.path.join(base, "state", "repair_map.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"runid": args.runid, "lib_root": C.LIB_ROOT,
                   "entries": entries}, f, ensure_ascii=False, indent=1)
    print(f"\n已写出 {out}")

    if missing or ambiguous:
        print("\n⚠ 有未解决的匹配问题，修好 OVERRIDES 后重跑本脚本。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
