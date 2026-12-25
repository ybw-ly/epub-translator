#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
bilingual_make.py —— 由「英文原书 epub」+「中文译本 epub」直接拼出逐段对照 epub。

不需要翻译项目目录，不调用任何 API，纯本地结构对齐。
译文段落以 class="tgt" 插在对应原文段落（class="src"）之后，原书其余部分
（封面、插图、CSS、目录）原样保留。

用法
----
    # 单本
    C:\\py\\python.exe bilingual_make.py <英文.epub> <中文.epub> [-o 输出.epub]

    # 只校验对齐情况，不生成文件
    C:\\py\\python.exe bilingual_make.py --check <英文.epub> <中文.epub>

    # 批量：扫 <系列目录> 下的英文 epub，自动到 <系列目录>\\译本\\ 找同名译文
    C:\\py\\python.exe bilingual_make.py --batch <系列目录> [--dry]

输出默认落在 <英文书所在目录>\\对照版\\<原名>（对照）.epub

实现要点（踩过的坑）
-------------------
* 插入用 lxml 元素引用 + addnext()，**不用 xpath 的 p[i] 索引路径**。
  一旦插入新节点，索引就失效，会导致原文/译文整体错位；
  元素引用不受影响，也就不需要「倒序处理」那套绕法。
* 段落配对是**严格 1:1 按位置**。某个文档段数对不上就整篇跳过（保持纯英文），
  绝不做「差不多就这样配」的模糊对齐——错配的对照版比没有对照版更糟。
* 除段数外还做一道长度比抽查（中文字符数 / 英文字符数），
  比例离谱的段落计入 odd 计数，用来兜住「段数恰好相等但内容错位」的情况。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import zipfile
from copy import deepcopy
from difflib import SequenceMatcher

try:
    from lxml import etree
except ImportError:
    sys.exit("需要 lxml：C:\\py\\python.exe -m pip install lxml")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------- 常量

# 正文可能挂在哪些标签上。p/h* 是常态；blockquote 是 Calibre 转换的产物
# （Gotrek & Felix 第 4/6/7/9/10 本的正文全是 <blockquote class="calibreN">）；
# div 兜住「正文直接塞在 div 里」的书。嵌套由 collect_blocks 的守卫处理。
BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "div", "li"}
HTML_EXT = (".xhtml", ".html", ".htm")

COVERAGE_MIN = 0.60         # 块元素覆盖的正文比例低于此值 → 说明标签没抓全
UNTRANSLATED_MIN_LEN = 15   # 短于此长度的块不判「未译」
MISALIGN_WARN = 0.02        # 错位段占比超过此值 → 整本标记为不可信

# 中文/英文字符数比的经验区间：超出这个范围说明很可能配错了段
RATIO_LO, RATIO_HI = 0.10, 1.60
RATIO_MIN_LEN = 60          # 太短的段落（标题、叹词）比例噪声大，不参与抽查

STYLE_CSS = """
/* ===== 对照版样式（bilingual_make.py 注入）===== */
p.tgt, h1.tgt, h2.tgt, h3.tgt, h4.tgt, h5.tgt, h6.tgt {
  color: #4a5568;
  border-left: 3px solid #cbd5e0;
  padding-left: 0.7em;
  margin-left: 0;
  text-indent: 0;
}
p.tgt { font-size: 0.95em; }
/* 对照版建议只用于精读；泛读请读纯英文原版 */
""".strip()


# ---------------------------------------------------------------- 解析

def _local(tag) -> str:
    """取标签的本地名（剥掉 {namespace}）。"""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def parse_xml(data: bytes):
    parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=True)
    return etree.fromstring(data, parser=parser)


def elem_text(el) -> str:
    return "".join(el.itertext()).strip()


def collect_blocks(root) -> list:
    """按文档顺序取出可配对的块级元素，跳过空段与嵌套块。"""
    out = []
    for el in root.iter():
        if _local(el.tag) not in BLOCK_TAGS:
            continue
        # 嵌套块（如 <li><p>）会让父子各算一次，只取最外层就够，取最内层更准
        if any(_local(d.tag) in BLOCK_TAGS for d in el.iterdescendants()):
            continue
        if not elem_text(el):
            continue
        out.append(el)
    return out


def coverage(root, blocks: list) -> float:
    """块元素抓到的正文字符数 / body 全部字符数。

    这是防「段数恰好相等但正文没抓到」的关键守卫：若某本书的正文
    不在我们认识的标签里（历史上 Dragonslayer 就是），en/zh 会双双为 0、
    段数相等、校验全绿，却什么也没配上。覆盖率会直接把这种情况暴露出来。
    """
    body = next((el for el in root.iter() if _local(el.tag) == "body"), root)
    total = len(elem_text(body))
    if total == 0:
        return 1.0
    grabbed = sum(len(elem_text(b)) for b in blocks)
    return min(1.0, grabbed / total)


def _is_untranslated(text: str) -> bool:
    """粗判：整段仍是英文（中译本里漏译的段落会原样保留）。

    只在段落够长时才判定——短块（'***'、人名、'I'）本来就不含汉字，
    一律判成「未译」会把正常配对误杀。
    """
    text = text.strip()
    if len(text) < UNTRANSLATED_MIN_LEN:
        return False
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    return cjk / len(text) < 0.05


# ---------------------------------------------------------------- 单文档转换

def transform_doc(en_data: bytes, zh_data: bytes):
    """返回 (新字节, 统计dict)；段数对不上时返回 (None, 统计dict)。"""
    en_root = parse_xml(en_data)
    zh_root = parse_xml(zh_data)
    if en_root is None or zh_root is None:
        return None, {"status": "解析失败", "en": 0, "zh": 0, "pairs": 0, "odd": 0, "untranslated": 0}

    en_blocks = collect_blocks(en_root)
    zh_blocks = collect_blocks(zh_root)

    stat = {"en": len(en_blocks), "zh": len(zh_blocks), "pairs": 0, "odd": 0,
            "untranslated": 0, "coverage": coverage(en_root, en_blocks)}
    if len(en_blocks) != len(zh_blocks):
        stat["status"] = "段数不符→跳过"
        return None, stat

    for eb, zb in zip(en_blocks, zh_blocks):
        e_text = elem_text(eb)
        z_text = elem_text(zb)

        # 中译本里这段还是英文 → 插进去只会得到一段重复的英文，跳过
        if _is_untranslated(z_text):
            stat["untranslated"] += 1
            continue

        # 长度比抽查。比例离谱 = 这一段配错了（典型成因：脚注被搬到章末，
        # 导致整章段落位移）。**宁可不给译文，也不能给错的对照。**
        if len(e_text) >= RATIO_MIN_LEN:
            ratio = len(z_text) / max(1, len(e_text))
            if not (RATIO_LO <= ratio <= RATIO_HI):
                stat["odd"] += 1
                continue

        # 译文节点：直接拷贝中文文档里的元素，保留斜体等行内标记
        new = deepcopy(zb)
        new.attrib.pop("id", None)
        cls = (new.get("class") or "").split()
        if "tgt" not in cls:
            cls.append("tgt")
        new.set("class", " ".join(cls))

        ecls = (eb.get("class") or "").split()
        if "src" not in ecls:
            ecls.append("src")
        eb.set("class", " ".join(ecls))

        eb.addnext(new)          # ← 元素引用插入，不受索引失效影响
        stat["pairs"] += 1

    inject_style(en_root)
    stat["status"] = "OK"
    return serialize(en_root, en_data), stat


def inject_style(root) -> None:
    ns = etree.QName(root).namespace
    q = f"{{{ns}}}style" if ns else "style"
    head = next((el for el in root.iter() if _local(el.tag) == "head"), None)
    if head is None:
        return
    style = etree.SubElement(head, q)
    style.set("type", "text/css")
    style.text = STYLE_CSS


def serialize(root, orig: bytes) -> bytes:
    etree.cleanup_namespaces(root)
    out = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    # 原文件若有 DOCTYPE，补回去（etree 不会自己输出）
    m = re.search(rb"<!DOCTYPE[^>]*(?:\[[^\]]*\])?[^>]*>", orig, re.S)
    if m:
        decl = re.match(rb"\s*<\?xml[^>]*\?>", out)
        pos = decl.end() if decl else 0
        out = out[:pos] + b"\n" + m.group(0) + out[pos:]
    return out


# ---------------------------------------------------------------- epub 读写

def html_names(z: zipfile.ZipFile) -> list:
    return [n for n in z.namelist() if n.lower().endswith(HTML_EXT)]


def _join(base: str, href: str) -> str:
    if not href:
        return ""
    p = os.path.normpath(os.path.join(base, href.split("#")[0]))
    return p.replace("\\", "/")


def nav_docs(z: zipfile.ZipFile) -> set:
    """挑出目录/导航/封面文档——它们不参与配对。

    两种语言的 TOC 是各自生成的，条目数天然对不上（英文 49 条 vs 中文 13 条），
    硬配只会污染统计并让工具误报「段数不符」。
    三重判据：OPF 的 properties="nav" / guide 的 type="toc" / 文件名兜底。
    """
    out = set()
    names = z.namelist()

    opf = next((n for n in names if n.lower().endswith(".opf")), None)
    if opf:
        try:
            root = parse_xml(z.read(opf))
        except Exception:
            root = None
        if root is not None:
            base = os.path.dirname(opf)
            for el in root.iter():
                tag = _local(el.tag)
                if tag == "item" and "nav" in (el.get("properties") or "").split():
                    out.add(_join(base, el.get("href")))
                if tag == "reference" and (el.get("type") or "").lower() == "toc":
                    out.add(_join(base, el.get("href")))

    stems = {"toc", "nav", "contents", "table_of_contents", "titlepage", "cover", "covers"}
    for n in names:
        if n.lower().endswith(HTML_EXT):
            if os.path.splitext(os.path.basename(n))[0].lower() in stems:
                out.add(n)
    return out


def is_toc_content(data: bytes) -> bool:
    """EPUB3 里目录页常靠 epub:type='toc' 标注，而不是文件名。"""
    return (b'epub:type="toc"' in data or b"epub:type='toc'" in data
            or b'role="doc-toc"' in data)


def looks_like_toc(root) -> bool:
    """识别既无文件名线索、也无 epub:type 标注的目录页。

    凯恩几本书的目录页叫 index_split_000.html，正文段落又同样挂在 <blockquote>
    上，只能看形态：块元素绝大多数是短链接。（不认出来就会混进配对，
    凭空多出上百个「仍是英文未译」的假警报。）
    """
    blocks = collect_blocks(root)
    if len(blocks) < 5:
        return False
    linked = sum(1 for b in blocks if any(_local(d.tag) == "a" for d in b.iter()))
    if linked / len(blocks) < 0.6:
        return False
    lens = sorted(len(elem_text(b)) for b in blocks)
    return lens[len(lens) // 2] <= 60


def is_nav_doc(z: zipfile.ZipFile, name: str, skip: set) -> bool:
    data = z.read(name)
    if name in skip or is_toc_content(data):
        return True
    return looks_like_toc(parse_xml(data))


def match_docs(en_names: list, zh_names: list):
    """按文件名（必要时退到 basename）配对两种语言里的同名文档。"""
    zh_set = set(zh_names)
    zh_by_base = {}
    for n in zh_names:
        zh_by_base.setdefault(os.path.basename(n).lower(), n)

    pairs, unmatched = [], []
    for n in en_names:
        if n in zh_set:
            pairs.append((n, n))
        elif os.path.basename(n).lower() in zh_by_base:
            pairs.append((n, zh_by_base[os.path.basename(n).lower()]))
        else:
            unmatched.append(n)
    return pairs, unmatched


def write_epub(src: zipfile.ZipFile, replacements: dict, out_path: str) -> None:
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    tmp = out_path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        # mimetype 必须是第一个条目、不压缩、且内容严格等于规范值。
        # 源文件常不合规（如 Vainglorious 的带 \r\n 且被压缩过），这里一律规范化。
        if "mimetype" in src.namelist():
            zo.writestr(zipfile.ZipInfo("mimetype"), b"application/epub+zip", zipfile.ZIP_STORED)
        for item in src.infolist():
            if item.filename == "mimetype":
                continue
            data = replacements.get(item.filename)
            if data is None:
                data = src.read(item.filename)
            zi = zipfile.ZipInfo(item.filename, date_time=item.date_time)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = item.external_attr
            zo.writestr(zi, data)
    os.replace(tmp, out_path)


# ---------------------------------------------------------------- 主流程

def run(en_path: str, zh_path: str, out_path: str | None, dry: bool = False) -> dict:
    name = os.path.basename(en_path)
    zen = zipfile.ZipFile(en_path)
    zzh = zipfile.ZipFile(zh_path)

    # 目录/导航/封面文档不参与配对
    skip = nav_docs(zen) | nav_docs(zzh)
    en_html = [n for n in html_names(zen) if not is_nav_doc(zen, n, skip)]
    pairs, unmatched = match_docs(en_html, html_names(zzh))
    n_nav = len(html_names(zen)) - len(en_html)

    replacements = {}
    total = {"pairs": 0, "odd": 0, "untranslated": 0, "skipped": 0,
             "docs": 0, "low_cov": 0, "blocks": 0}
    skipped_docs = []
    low_cov_docs = []
    untrans_docs = []

    for en_name, zh_name in pairs:
        new_data, stat = transform_doc(zen.read(en_name), zzh.read(zh_name))
        total["docs"] += 1
        total["blocks"] += stat.get("en", 0)
        if stat.get("coverage", 1.0) < COVERAGE_MIN:
            total["low_cov"] += 1
            low_cov_docs.append((os.path.basename(en_name), stat["coverage"]))
        if new_data is None:
            total["skipped"] += 1
            skipped_docs.append((os.path.basename(en_name), stat.get("en"), stat.get("zh")))
            continue
        replacements[en_name] = new_data
        total["pairs"] += stat["pairs"]
        total["odd"] += stat["odd"]
        total["untranslated"] += stat["untranslated"]
        if stat["untranslated"]:
            untrans_docs.append((os.path.basename(en_name), stat["untranslated"]))

    total["unmatched"] = len(unmatched)

    misalign = total["odd"] / max(1, total["blocks"])
    total["misalign"] = misalign
    problems = total["skipped"] + total["low_cov"] + len(unmatched)
    if total["pairs"] == 0:
        tag = "不可用"
    elif problems or misalign > MISALIGN_WARN:
        tag = "部分跳过"
    else:
        tag = "OK"
    print(f"[{tag}] {name}")
    print(f"    正文文档 {total['docs']} 个（跳过 {total['skipped']}）"
          f"｜目录页 {n_nav} 个不参与配对"
          f"｜已配 {total['pairs']}/{total['blocks']} 段"
          f"｜错位未配 {total['odd']}｜英文未译未配 {total['untranslated']}")
    if misalign > MISALIGN_WARN:
        print(f"    ⚠ 错位段占 {misalign:.1%}（> {MISALIGN_WARN:.0%}）——"
              f"这本书的段落顺序与原文不一致（脚注搬动/段落重建过），"
              f"错位处已自动不插译文，整本请谨慎使用")
    if untrans_docs:
        print(f"    · 中译本里仍是英文的段落 {total['untranslated']} 段，分布在："
              + ", ".join(f"{d}({c})" for d, c in sorted(untrans_docs, key=lambda x: -x[1])[:4]))
    if unmatched:
        print(f"    ⚠ 译文里找不到对应的英文文档 {len(unmatched)} 个：{unmatched[:3]}")
    if low_cov_docs:
        print(f"    ⚠ 正文覆盖率不足的文档 {len(low_cov_docs)} 个"
              f"（正文可能不在 p/blockquote/div 里）："
              + ", ".join(f"{d} {c:.0%}" for d, c in low_cov_docs[:3]))
    for d, e, z in skipped_docs:
        print(f"    ⚠ 跳过 {d}：英文 {e} 段 / 中文 {z} 段（差 {abs((e or 0) - (z or 0))}）")
    if total["odd"]:
        pct = total["odd"] / max(1, total["pairs"]) * 100
        flag = "  ← 比例异常偏多，建议抽查" if pct > 2 else ""
        print(f"    ⚠ 长度比异常占 {pct:.2f}%{flag}")

    if dry or out_path is None:
        return total

    if total["pairs"] == 0:
        print("    ✗ 一段都没配上，不写文件——"
              "生成一个名叫「对照」却没有对照的 epub 只会误导")
        return total

    write_epub(zen, replacements, out_path)
    size = os.path.getsize(out_path) / 1024 / 1024
    print(f"    → {out_path}  ({size:.1f} MB)")
    return total


# ---------------------------------------------------------------- 批量

def _norm_stem(stem: str) -> str:
    s = re.sub(r"^\d+\s*[-_.]?\s*", "", stem)      # 去掉 "02 - " 前缀
    s = re.sub(r"[（(]\s*(译文|对照|中文版)\s*[)）]", "", s)
    s = s.replace("’", "'").lower()
    return re.sub(r"[^a-z0-9]", "", s)


def find_translation(en_path: str, zh_dir: str):
    stem = os.path.splitext(os.path.basename(en_path))[0]
    key = _norm_stem(stem)
    if not os.path.isdir(zh_dir):
        return None
    cands = [f for f in os.listdir(zh_dir)
             if f.lower().endswith(".epub") and "译文" in f]
    if not cands:
        return None
    best, best_score = None, 0.0
    for f in cands:
        k = _norm_stem(os.path.splitext(f)[0])
        score = 1.0 if k == key else SequenceMatcher(None, k, key).ratio()
        if score > best_score:
            best, best_score = f, score
    return os.path.join(zh_dir, best) if best_score >= 0.75 else None


def batch(root: str, outdir_name: str, dry: bool) -> None:
    en_files = sorted(f for f in os.listdir(root)
                      if f.lower().endswith(".epub") and "（译文）" not in f
                      and "（对照）" not in f and ".bak" not in f)
    if not en_files:
        print(f"{root} 下没找到英文 epub")
        return

    zh_dir = os.path.join(root, "译本")
    outdir = os.path.join(root, outdir_name)
    print(f"系列目录：{root}")
    print(f"译文目录：{zh_dir}")
    print(f"共 {len(en_files)} 本英文书\n")

    agg = {"pairs": 0, "odd": 0, "books": 0, "skipped_books": 0,
           "skipped_docs": 0, "low_cov": 0}
    problems = []
    for f in en_files:
        en_path = os.path.join(root, f)
        zh_path = find_translation(en_path, zh_dir)
        if not zh_path:
            print(f"[无译文] {f}\n")
            agg["skipped_books"] += 1
            problems.append((f, "找不到对应译文"))
            continue
        out_path = os.path.join(outdir, os.path.splitext(f)[0] + "（对照）.epub")
        st = run(en_path, zh_path, out_path, dry=dry)
        agg["pairs"] += st["pairs"]
        agg["odd"] += st["odd"]
        agg["skipped_docs"] += st["skipped"]
        agg["low_cov"] += st["low_cov"]
        agg["books"] += 1
        if st["pairs"] == 0 or st["low_cov"]:
            problems.append((f, f"配对 {st['pairs']} 段 / 覆盖率不足文档 {st['low_cov']} 个"))
        elif st["misalign"] > MISALIGN_WARN:
            problems.append((f, f"错位段占 {st['misalign']:.1%}，"
                                f"错位处未插译文，整本请谨慎使用"))
        elif st["skipped"]:
            problems.append((f, f"{st['skipped']} 个文档段数不符（该文档保持纯英文）"))
        elif st["untranslated"]:
            problems.append((f, f"中译本里有 {st['untranslated']} 段仍是英文，未插译文"))
        print()

    print("=" * 62)
    print(f"完成 {agg['books']} 本｜配对段落合计 {agg['pairs']}"
          f"｜比例异常 {agg['odd']}｜跳过文档 {agg['skipped_docs']}"
          f"｜覆盖率不足 {agg['low_cov']}")
    if problems:
        print("\n需要留意的书：")
        for f, why in problems:
            print(f"  - {f}：{why}")
    if not dry:
        print(f"\n输出目录：{outdir}")


# ---------------------------------------------------------------- CLI

def main() -> None:
    ap = argparse.ArgumentParser(description="英中 epub → 逐段对照 epub")
    ap.add_argument("en", nargs="?", help="英文 epub")
    ap.add_argument("zh", nargs="?", help="中文译本 epub")
    ap.add_argument("-o", "--out", help="输出路径")
    ap.add_argument("--check", action="store_true", help="只校验对齐，不生成")
    ap.add_argument("--batch", metavar="DIR", help="批量处理整个系列目录")
    ap.add_argument("--outdir", default="对照版", help="批量输出子目录名（默认 对照版）")
    ap.add_argument("--dry", action="store_true", help="批量时只校验不生成")
    args = ap.parse_args()

    if args.batch:
        batch(args.batch, args.outdir, args.dry)
        return

    if not args.en or not args.zh:
        ap.print_help()
        sys.exit(1)

    out = args.out
    if out is None and not args.check:
        stem = os.path.splitext(os.path.basename(args.en))[0]
        out = os.path.join(os.path.dirname(os.path.abspath(args.en)), "对照版", stem + "（对照）.epub")
    run(args.en, args.zh, out, dry=args.check)


if __name__ == "__main__":
    main()
