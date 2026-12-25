# -*- coding: utf-8 -*-
"""PDF 导入器：PyMuPDF 逐页提取文本与图片 → files/blocks 入库。

- 行→段合并（间隙/缩进/字号突变）；页眉页码过滤；整页扫描图跳过
- 页分类：文本页 / 图片页（字符 <30）/ 渲染页（垃圾字符率 >0.2，ToUnicode 损坏自动 OCR 兜底）
- 图片 xref 去重；缩略图导入时渲染（dpi=96）；渲染页大图惰性（OCR 时渲染）
- files 每页一行 path=pages/pNNN.xhtml；页 xhtml 由构建器生成（source/ 中无此文件）
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import fitz  # PyMuPDF

from .. import db
from ..epub.extract import normalize_text
from ..epub.parse import EpubError, detect_language
from ..projects import _now

GARBAGE_RE = re.compile("[" + chr(0xFFFD) + chr(0xEE80) + "-" + chr(0xEFA3) + chr(0) + "-" + chr(8) + chr(0x0B) + chr(0x0C) + chr(0x0E) + "-" + chr(0x1F) + "]")
PAGE_NO_RE = re.compile(r"^\s*\d+\s*$")
MIN_TEXT_CHARS = 30        # 低于此字符数 → 图片页
GARBAGE_RATIO = 0.2        # 垃圾字符率高于此 → 渲染页（OCR 兜底）
HEADER_ZONE = 0.06         # 页顶 6% 视为页眉候选区
FOOTER_ZONE = 0.95         # 页底 95% 以下视为页码候选区
HEADER_REPEAT = 0.6        # 页眉跨页重复率阈值
MAX_LINES_PER_PARA = 10    # 单段最大行数（防整页合并成超长段，拖慢翻译）
SCAN_IMAGE_RATIO = 0.70    # 占页面积 ≥70% 的图 → 扫描背景，跳过
MIN_IMAGE_H = 48           # 低于此高度的图 → 装饰，跳过
THUMB_DPI = 96
OCR_DPI = 200              # 惰性渲染页的 OCR 分辨率（写 source/pages/pNNN.png）


def _page_path(page_no: int) -> str:
    return f"pages/p{page_no:04d}.xhtml"


def _hdr_key(text: str) -> str:
    """页眉比对键：去掉数字、压缩空白、小写（页眉通常带页码）。"""
    return re.sub(r"\s+", " ", re.sub(r"\d+", "", text or "")).strip().lower()


def _garbage_ratio(text: str) -> float:
    if not text:
        return 0.0
    n = sum(1 for c in text if GARBAGE_RE.match(c))
    return n / len(text)


def _line_size(ln: dict) -> float:
    """行的字号：取最长 span 的，而不是 max —— 一个词一个 span 的 PDF 里
    字号抖动很大（4.8~6.9），用 max 会让「字号突变 > 20%」规则误触发、把段落切碎。"""
    best_t, best_s = "", 0.0
    for s in ln.get("spans", []):
        t = s.get("text", "")
        if len(t) > len(best_t):
            best_t, best_s = t, s.get("size") or 0.0
    return best_s or max(((s.get("size") or 0) for s in ln.get("spans", [])), default=0.0)


def _line_text(ln: dict) -> str:
    """把一行的 span 拼成文本。

    ⚠️ 有些 PDF 把一个词放一个 span，**词间空格不在任何 span 的文本里**，
    只体现在 x 间隙上。直接 "".join 会把整行粘成一坨
    （"themoralistisusefultothecreatoraswellas"）。所以按间隙判：
    间隙 > 0.2×字号 → 补一个空格；间隙≈0（只是被拆开的同一串字符）→ 直接接上。
    """
    out: list[str] = []
    prev_x1 = None
    for s in ln.get("spans", []):
        t = s.get("text", "")
        if not t:
            continue
        if out and prev_x1 is not None:
            if s["bbox"][0] - prev_x1 > 0.2 * max(s.get("size") or 0, 1):
                out.append(" ")
        out.append(t)
        prev_x1 = s["bbox"][2]
    return "".join(out)


def _v_overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    """两个竖直区间的重叠比例（相对于较矮的那个）。"""
    lo, hi = max(a0, b0), min(a1, b1)
    if hi <= lo:
        return 0.0
    h = min(a1 - a0, b1 - b0)
    return (hi - lo) / h if h > 0 else 0.0


# ⚠️ 两个框要算「同一视觉行」，除了竖直重叠，还必须**水平基本不相交**。
# 扫描/OCR 类 PDF 的行 y 坐标有 ±4pt 抖动，而行高只有 ~10pt，于是**相邻的不同文本行**
# 竖直重叠率会超过 50%，被误判成「同一行的多个框」，再按 x 排序 → 整段文字被打乱
# （实测《The Well Wrought Urn》第 3 页把 5 条正文行并成一行，句子碎成
#  "common approach, ...,rate essays; but I offer it ..." 这种）。
# 真正的同排框（正文 + 页边页码）是水平分开的，重叠率接近 0。
H_OVERLAP_MAX = 0.30


def _h_overlap(a: tuple, b: tuple) -> float:
    """两个 bbox 的水平重叠比例（相对于较窄的那个）。"""
    lo, hi = max(a[0], b[0]), min(a[2], b[2])
    if hi <= lo:
        return 0.0
    w = min(a[2] - a[0], b[2] - b[0])
    return (hi - lo) / w if w > 0 else 0.0


def _union(a: tuple, b: tuple) -> tuple:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _order_lines(lines: list[dict]) -> list[dict]:
    """决定用 PyMuPDF 的原始顺序，还是几何排序。

    PyMuPDF 按**内容流**返回行，通常就是阅读顺序。几何排序（按 y0,x0）看着稳妥，
    实际会把带边注/双栏/跨页续行的版面打乱——实测《实用批评》被排成
    "Apart from these logical connections the question."（正确的顺序是
    "question. / Apart from these / logical connections the"）。

    所以默认信 PyMuPDF 的顺序；只有当它明显不单调（y 频繁回退）时才改成几何排序。
    """
    if len(lines) < 3:
        return lines
    ys = [l["bbox"][1] for l in lines]
    back = sum(1 for a, b in zip(ys, ys[1:]) if b < a - 1.0)
    if back <= len(ys) * 0.25:
        return lines
    return sorted(lines, key=lambda l: (l["bbox"][1], l["bbox"][0]))


def _rows(lines: list[dict]) -> list[dict]:
    """把 PyMuPDF 的「行」框聚成**视觉行**。

    ⚠️ 有些 PDF 把同一个视觉行拆成多个框（一个短语一个框），而且**在内容流里是
    按 y 递减排的**。所以不能拿「上一个框的底边」当行底——那样测出的行距会被夸大
    （本该 3pt 算成 5pt），越过 0.8×字号的阈值，于是**每个视觉行都变成一个独立段落**，
    句子被切碎（实测《圣林》段落均长只有 46 字符，正常应 200~400）。

    正解：按**竖直重叠**聚行，并维护整行的 top/bottom（取该行所有框的极值）。
    """
    lines = _order_lines(lines)
    rows: list[dict] = []
    for ln in lines:
        if not _line_text(ln).strip():
            continue
        y0, y1 = ln["bbox"][1], ln["bbox"][3]
        if rows:
            r = rows[-1]
            same_row = (_v_overlap(y0, y1, r["top"], r["bottom"]) >= 0.5
                        and _h_overlap(ln["bbox"], r["bbox"]) <= H_OVERLAP_MAX)
            if same_row:
                r["boxes"].append(ln)
                r["top"] = min(r["top"], y0)
                r["bottom"] = max(r["bottom"], y1)
                r["bbox"] = _union(r["bbox"], ln["bbox"])
                continue
        rows.append({"boxes": [ln], "top": y0, "bottom": y1, "bbox": ln["bbox"]})
    for r in rows:
        r["boxes"].sort(key=lambda l: l["bbox"][0])
        r["size"] = max((_line_size(b) for b in r["boxes"]), default=0.0)
        r["x0"] = min(b["bbox"][0] for b in r["boxes"])
    return rows


def _row_text(row: dict) -> str:
    """把一行的多个框拼成文本。框间按 x 间隙决定要不要补空格（同 _line_text）。"""
    out = ""
    prev_x1 = None
    for b in row["boxes"]:
        t = normalize_text(_line_text(b))
        if not t:
            continue
        if out and prev_x1 is not None and b["bbox"][0] - prev_x1 > 0.2 * (_line_size(b) or 1):
            out += " "
        out += t
        prev_x1 = b["bbox"][2]
    return out


def _group_rows(lines: list[dict], page_h: float = 0.0) -> list[list[dict]]:
    """视觉行 → 段落，返回段落的「视觉行」列表。

    page_h > 0 时，页眉区（顶部 HEADER_ZONE）与页脚区（底部）的行**各自独立成段**，
    不参与向下合并 —— 否则运行页眉会被并进正文段落、被当成正文翻译。
    """
    rows = _rows(lines)
    if not rows:
        return []
    hdr_y = page_h * HEADER_ZONE if page_h else 0.0
    ftr_y = page_h * FOOTER_ZONE if page_h else 0.0
    full_w = max(r["bbox"][2] - r["bbox"][0] for r in rows)
    for i, r in enumerate(rows):
        if ftr_y and r["top"] > ftr_y:
            r["hdr"] = True
        elif hdr_y and r["top"] < hdr_y:
            # 页首裁切可能从正文开始，只有等宽、左对齐的连续小写句才解除隔离。
            nxt = rows[i+1] if i+1 < len(rows) else None
            text = _row_text(r).strip()
            continuation = (nxt and text[:1].islower() and not _ends_sentence(text)
                and _row_text(nxt).lstrip()[:1].islower()
                and abs(r["x0"] - nxt["x0"]) < 4
                and r["bbox"][2] - r["bbox"][0] >= .94 * full_w
                and nxt["bbox"][2] - nxt["bbox"][0] >= .94 * full_w
                and 0 < nxt["top"] - r["top"] <= 2.5 * (r["bottom"] - r["top"]))
            if not continuation:
                r["hdr"] = True

    # 用**行**距中位数标定段间距。老排版/扫描件的行距常远大于字号，固定 0.8×字号
    # 会把每一行都判成新段。段间距一般是行距的 1.5~2 倍，取两者较大值更稳，
    # 正常版面（行距≈字号）不受影响。
    # ⚠️ 必须用行距、不能用框间距——同一行内那些 0.4~1pt 的微小间隙会把中位数
    # 拉到毫无意义（实测算出 1.34pt，阈值反而降了）。
    pitches = [rows[i + 1]["top"] - rows[i]["bottom"] for i in range(len(rows) - 1)]
    pitches = [p for p in pitches if p > 0]
    med = sorted(pitches)[len(pitches) // 2] if pitches else 0.0

    groups: list[list[dict]] = []
    cur: list[dict] = []
    for r in rows:
        if cur:
            prev = cur[-1]
            new_para = bool(r.get("hdr") or cur[0].get("hdr"))
            if not new_para:
                new_para = (r["top"] - prev["bottom"]) > max(0.8 * max(r["size"], 1), 1.6 * med)
            if not new_para and abs(r["x0"] - prev["x0"]) > 24:
                new_para = True  # 缩进/换栏
            if not new_para and prev["size"] and abs(r["size"] - prev["size"]) / prev["size"] > 0.2:
                new_para = True  # 字号突变
            if new_para:
                groups.append(cur)
                cur = []
        cur.append(r)
    if cur:
        groups.append(cur)
    # 超长段按句末断开（原来是无条件每 10 行断一次 → 必然腰斩句子），
    # 再把「上一段没写完、下一段小写续写」的碎段并回去（y 抖动会造出假段间距）。
    full_w = max((r["bbox"][2] - r["bbox"][0]) for r in rows) if rows else 0.0
    return _merge_continuations(
        [g for grp in groups for g in _split_oversize(grp)], full_w)


SENT_END = (".", "!", "?", "…", "。", "！", "？", ":", "：")
TAIL_CHARS = "\"')]”’」』"
MIN_LINES_PER_PARA = 2


def _ends_sentence(text: str) -> bool:
    t = text.rstrip()
    if not t:
        return False
    i = len(t) - 1
    while i >= 0 and t[i] in TAIL_CHARS:
        i -= 1
    return i >= 0 and t[i] in SENT_END


def _split_oversize(group: list[dict]) -> list[list[dict]]:
    """段落行数超上限时，优先在**句末**断开，而不是硬切在 MAX 行。"""
    if len(group) <= MAX_LINES_PER_PARA:
        return [group]
    out: list[list[dict]] = []
    cur: list[dict] = []
    for r in group:
        cur.append(r)
        if len(cur) >= MAX_LINES_PER_PARA:
            cut = len(cur)
            for i in range(len(cur) - 1, MIN_LINES_PER_PARA - 1, -1):
                if _ends_sentence(_row_text(cur[i])):
                    cut = i + 1
                    break
            out.append(cur[:cut])
            cur = cur[cut:]
    if cur:
        out.append(cur)
    return out


def _merge_continuations(groups: list[list[dict]], full_w: float = 0.0) -> list[list[dict]]:
    """把明显是「同一段被切开」的相邻段合并。

    判据：上一段末行不以句末标点结束、且**该行是满行**（排到右边距 ——
    段落中间的行一定排满，页眉/居中标题不会），下一段首行以**小写字母**开头
    （英文段落一律以大写/引号开头，所以小写开头必然是续写）。
    """
    out: list[list[dict]] = []
    for g in groups:
        if not g:
            continue
        if g[0].get("hdr"):          # 页眉/页脚自成一段，不并进正文
            out.append(g)
            continue
        if out and out[-1][0].get("hdr"):
            # 上一段是页眉/页脚 → 也不能被它吞并（否则页眉文字会被并进正文段落，
            # 既污染译文，又切断跨页句子）。实测《Literary Theory》页眉
            # "Preface to the Anniversary Edition ix" 宽度达满行的 72%，单靠满行判据拦不住。
            out.append(g)
            continue
        if out:
            pr = out[-1][-1]
            prev_txt = _row_text(pr).rstrip()
            head = _row_text(g[0]).lstrip()
            w = pr["bbox"][2] - pr["bbox"][0]
            is_full = (not full_w) or w >= 0.7 * full_w
            if is_full and prev_txt and head and not _ends_sentence(prev_txt):
                c0 = head[0]
                if c0.islower() or (c0 in "([{‘“" and len(head) > 1 and head[1].islower()):
                    out[-1] = out[-1] + g
                    continue
        out.append(g)
    return out


# 行尾断词连字符：ASCII 连字符 + U+2010；软连字符 U+00AD 直接删掉
HYPHEN_CHARS = ("-", "‐")
SOFT_HYPHEN = "­"


def _join_rows(rows_txt: list[str]) -> str:
    """把段内各行接成**一整行**（不再用 \\n —— 那会在 epub 里变成 <br/> 硬换行，
    把中文段落按英文印刷行的位置切碎）。行尾断词（软连字符 / 连字符）接回。"""
    out = ""
    for t in rows_txt:
        if not t:
            continue
        if not out:
            out = t
            continue
        if out.endswith(SOFT_HYPHEN):
            # 软连字符 = 明确的断词点，无条件接回
            out = out[:-1] + t
        elif out.endswith(HYPHEN_CHARS) and t[:1].islower():
            out = out[:-1].rstrip() + t
        else:
            out = out + " " + t
    return out.replace(SOFT_HYPHEN, "")


def _merge_lines_to_paragraphs(lines: list[dict], page_h: float = 0.0) -> list[str]:
    """行→段合并，返回段落文本。段内各视觉行接成一整行。"""
    paras: list[str] = []
    for group in _group_rows(lines, page_h):
        t = _join_rows([x for x in (_row_text(r) for r in group) if x])
        if t:
            paras.append(t)
    return paras


def _merge_para_y(lines: list[dict], page_h: float = 0.0) -> list[float]:
    """与 _merge_lines_to_paragraphs 同源，返回每段首行 y0（重建排版用）。"""
    return [g[0]["top"] for g in _group_rows(lines, page_h) if g]


def _extract_images(page, xref_seen: set, save_dir: Path, page_no: int, page_area: float,
                    has_text_layer: bool) -> list[dict]:
    """提取页内嵌入图片。返回 img 块 dict 列表。"""
    blocks = []
    try:
        imgs = page.get_images(full=True)
    except Exception:
        return blocks
    page_h = max(page.rect.height, 1)
    for idx, (xref, smask, w, h, bpc, cs, altcs, name, filt, ref) in enumerate(imgs):
        if xref in xref_seen:
            continue  # 多页复用（logo/装饰）
        if not w or h < MIN_IMAGE_H:
            continue  # 装饰性小图
        # 整页扫描背景跳过（仅文本页适用：≥70% 页面积）
        if has_text_layer and (w * h) / page_area >= SCAN_IMAGE_RATIO:
            xref_seen.add(xref)
            continue
        try:
            info = page.parent.extract_image(xref)
        except Exception:
            continue
        xref_seen.add(xref)
        ext = info.get("ext", "png")
        data = info.get("image")
        if not data:
            continue
        # JPX 解码可能膨胀，>3MB 转 JPEG
        if len(data) > 3 << 20 and ext != "jpeg":
            try:
                from PIL import Image
                import io
                im = Image.open(io.BytesIO(data))
                im = im.convert("RGB")
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=90)
                data = buf.getvalue()
                ext = "jpeg"
            except Exception:
                pass
        fname = f"p{page_no:04d}_i{idx}.{ext}"
        (save_dir / fname).write_bytes(data)
        # 图片在页内的 y 位置（渲染 bbox 中心）
        try:
            rect = page.get_image_rects(xref)
            y0 = rect[0].y0 / page_h if rect else 0.0
        except Exception:
            y0 = 0.0
        blocks.append({
            "path": f"page/img{idx + 1}",
            "kind": "img",
            "tag": "img",
            "text": "",
            "text_hash": "",
            "img_path": f"images/{fname}",
            "page_no": page_no,
            "pos_y": round(y0, 4),
        })
    return blocks


def import_pdf(src: Path, pdir: Path) -> dict:
    """导入 PDF。pdir 已创建。失败抛 EpubError。"""
    try:
        doc = fitz.open(str(src))
    except Exception as e:
        raise EpubError(f"无法打开 PDF：{e}") from e

    if doc.needs_pass:
        doc.close()
        raise EpubError("PDF 已加密，暂不支持")

    src_dir = pdir / "source"
    img_dir = src_dir / "images"
    thumb_dir = src_dir / "thumbs"
    for d in (img_dir, thumb_dir):
        d.mkdir(parents=True, exist_ok=True)

    try:
        # 原件副本 + sha256
        import hashlib
        book_copy = pdir / "book.pdf"
        sha = hashlib.sha256()
        with open(src, "rb") as fin, open(book_copy, "wb") as fout:
            while chunk := fin.read(1 << 20):
                sha.update(chunk)
                fout.write(chunk)

        page_count = doc.page_count
        xref_seen: set = set()
        all_header_cands: list[tuple[int, str]] = []   # (page_no, 行文本) 页眉候选
        all_blocks: dict[int, list[dict]] = {}         # page_no -> blocks
        page_class: dict[int, str] = {}                # page_no -> text|image|render
        text_samples: list[str] = []

        # 第一遍：文本提取 + 图片提取 + 页分类
        for pno in range(page_count):
            page = doc[pno]
            page_h = page.rect.height
            page_area = page.rect.width * page_h
            try:
                d = page.get_text("dict")
            except Exception:
                d = {"blocks": []}
            lines = []
            for b in d.get("blocks", []):
                if b.get("type") != 0:
                    continue
                for ln in b.get("lines", []):
                    spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                    if not spans:
                        continue
                    lines.append({"bbox": ln["bbox"], "spans": spans})

            full_text = " ".join(_line_text(ln) for ln in lines)
            chars = len(full_text.strip())

            if chars < MIN_TEXT_CHARS:
                page_class[pno] = "image"
                all_blocks[pno] = []
            elif _garbage_ratio(full_text) > GARBAGE_RATIO:
                page_class[pno] = "render"  # ToUnicode 损坏 → 整页 OCR
                # 占位 img 块：OCR 时惰性渲染 source/pages/pNNN.png
                all_blocks[pno] = [{
                    "path": "page/img1",
                    "kind": "img",
                    "tag": "img",
                    "text": "",
                    "text_hash": "",
                    "img_path": f"pages/p{pno:04d}.png",
                    "page_no": pno,
                }]
            else:
                page_class[pno] = "text"
                # 页眉候选收集（跨页去重用）
                for ln in lines:
                    if ln["bbox"][1] < page_h * HEADER_ZONE:
                        t = normalize_text(_line_text(ln))
                        if t and len(t) < 80:
                            all_header_cands.append((pno, t))
                # 行→段（记录每段 y 位置，重建排版还原用）
                paras = _merge_lines_to_paragraphs(lines, page_h)
                para_y = _merge_para_y(lines, page_h)
                blocks = []
                for i, para in enumerate(paras):
                    blocks.append({
                        "path": f"page/p{i + 1}",
                        "kind": "elem",
                        "tag": "p",
                        "text": para,
                        "text_hash": "",
                        "img_path": "",
                        "page_no": pno,
                        "pos_y": round(para_y[i] / page_h, 4) if para_y else 0.0,
                    })
                all_blocks[pno] = blocks
                if len(text_samples) < 3 and blocks:
                    text_samples.append(blocks[0]["text"])
                # 页内嵌入图（文本页的插图/扫描背景过滤）
                img_blocks = _extract_images(page, xref_seen, img_dir, pno, page_area, has_text_layer=True)
                all_blocks[pno].extend(img_blocks)

        # 图片页：尝试提取嵌入图（画集常为嵌入大图）
        for pno in range(page_count):
            if page_class[pno] != "image":
                continue
            page = doc[pno]
            page_area = page.rect.width * page.rect.height
            img_blocks = _extract_images(page, xref_seen, img_dir, pno, page_area, has_text_layer=False)
            if img_blocks:
                all_blocks[pno] = img_blocks
            else:
                # 无嵌入图 → 渲染页（OCR 惰性渲染）
                page_class[pno] = "render"
                all_blocks[pno] = [{
                    "path": "page/img1",
                    "kind": "img",
                    "tag": "img",
                    "text": "",
                    "text_hash": "",
                    "img_path": f"pages/p{pno:04d}.png",
                    "page_no": pno,
                }]

        # 页眉去重：跨页重复率 ≥ 60% 的行文本集合
        # ⚠️ 必须**去掉数字再比对**：运行页眉往往带页码
        #    （"viii Preface to the Anniversary Edition" / "Preface ... ix"），
        #    带页号就逐页不同，精确比对永远命中不了 → 页眉被当正文翻译、还会切断跨页句子。
        if all_header_cands:
            from collections import Counter
            counts = Counter(_hdr_key(t) for _, t in all_header_cands)
            repeat_headers = {k for k, c in counts.items()
                              if c >= page_count * HEADER_REPEAT and len(k) >= 4}
        else:
            repeat_headers = set()
        # 从文本块中剔除页眉
        for pno in list(all_blocks):
            all_blocks[pno] = [b for b in all_blocks[pno]
                               if not (b["kind"] == "elem" and any(
                                   h in _hdr_key(b["text"]) for h in repeat_headers)
                                   and len(b["text"]) < 80)]
            # 页码块剔除（纯数字短块）
            all_blocks[pno] = [b for b in all_blocks[pno]
                               if not (b["kind"] == "elem" and PAGE_NO_RE.match(b["text"]))]

        # 第二遍：缩略图（dpi=96 JPEG）
        for pno in range(page_count):
            try:
                pix = doc[pno].get_pixmap(dpi=THUMB_DPI)
                pix.save(str(thumb_dir / f"p{pno:04d}.jpg"), jpg_quality=72)
                pix = None
            except Exception:
                pass

        # 封面：第 1 页缩略图
        thumb0 = thumb_dir / "p0000.jpg"
        if thumb0.exists():
            shutil.copyfile(thumb0, pdir / "cover.jpg")

        # 语言检测
        sample = " ".join(text_samples)[:8000]
        src_lang, suggest_tgt = detect_language(sample)

        # 入库
        state = pdir / "state.db"
        db.init_db(state)
        conn = db.connect(state)
        meta = {
            "fmt": "pdf",
            "title": Path(src).stem,
            "src_name": src.name,
            "src_hash": sha.hexdigest(),
            "book_size": book_copy.stat().st_size,
            "version": "pdf",
            "src_lang": src_lang,
            "tgt_lang": suggest_tgt,
            "created": _now(),
            "page_count": page_count,
            "text_pages": sum(1 for c in page_class.values() if c == "text"),
            "img_pages": sum(1 for c in page_class.values() if c in ("image", "render")),
        }
        for k, v in meta.items():
            db.set_meta(conn, k, v)

        n_total = 0
        for pno in range(page_count):
            blocks = all_blocks.get(pno, [])
            cur = conn.execute(
                "INSERT INTO files(path,kind,size,status,block_count) VALUES(?,?,?,'ok',?)",
                (_page_path(pno), "xhtml", 0, len(blocks)),
            )
            fid = cur.lastrowid
            for i, b in enumerate(blocks):
                conn.execute(
                    "INSERT INTO blocks(file_id,path,kind,tag,text,text_hash,seq,img_path,page_no,pos_y) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (fid, b["path"], b["kind"], b.get("tag", "p"), b["text"],
                     b.get("text_hash", ""), i, b.get("img_path", ""),
                     b.get("page_no", 0), b.get("pos_y", 0.0)),
                )
            n_total += len(blocks)
        conn.commit()
        conn.close()
        doc.close()
        return {"meta": meta, "n_blocks": n_total, "n_files": page_count}
    except Exception:
        doc.close()
        shutil.rmtree(pdir, ignore_errors=True)
        raise
