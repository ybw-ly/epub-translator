# -*- coding: utf-8 -*-
"""文字块提取与译文回嵌（核心算法）。

三级粒度：
- 简单块（elem）：元素只含文本+内联标签 → 整元素一个块
- 占位块（mixed）：元素内嵌 `<img>` → 整元素**一个块**，`<img>` 在原位写成 {{IMG}} 占位符
  （关键：这样夹在公式图之间的文字能整段翻译、保住上下文；回嵌时按占位符切分、把原图插回原位）
- 碎片块（tn）：元素内含 ruby/object/audio 等**其它**混合内容 → 降级为 DFS 序文本节点分段

块路径（稳定、可回嵌）：body/div[2]/p[3]，同标签兄弟计数（nth-of-type 语义）；
tn 段追加 ::tn[i]，i 为元素内部 DFS 序非空白文本节点序号（跳过混合内容子树）。
回嵌时重新解析原字节按路径定位，确定性无歧义。
"""
from __future__ import annotations

import hashlib
import re
from typing import Optional

from bs4 import BeautifulSoup, NavigableString, Tag

from .parse import decode_bytes

BLOCK_TAGS = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th",
    "caption", "figcaption", "dt", "dd", "address",
}
# 直接含文本且无块级后代时自身成块
CONDITIONAL_BLOCK_TAGS = {"div", "blockquote"}
# 元素内含这些 → 混合内容（img 走占位符方案，其余走 tn 分段）
MIXED_TRIGGER = {"img", "ruby", "rt", "rp", "object", "iframe", "embed", "audio", "video"}
# 内嵌 img 的占位符。只有「元素的混合内容里全是 img」才用占位符方案：
# 整段一个块 → 模型看得见上下文 → 译文通顺；回嵌时按此切分，把原 img 元素插回原位。
IMG_PLACEHOLDER = "{{IMG}}"
IMG_PLACEHOLDER_RE = re.compile(r"\{\{\s*img\s*\}\}|\{\s*img\s*\}", re.I)
# 整子树跳过（不提取也不深入）
SKIP_TAGS = {"script", "style", "svg", "math", "pre", "code", "noscript", "template", "head"}
# 块级后代 → 使 div/blockquote 不自身成块
BLOCK_LEVEL = {
    "div", "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "table",
    "tr", "blockquote", "section", "article", "figure", "pre", "address", "hr",
    "dl", "dt", "dd", "form", "fieldset", "nav", "aside", "header", "footer", "main",
}
INLINE_TAGS = {
    "a", "abbr", "b", "bdi", "bdo", "big", "cite", "code", "del", "dfn", "em", "i",
    "ins", "kbd", "mark", "q", "s", "samp", "small", "span", "strong", "sub", "sup",
    "time", "tt", "u", "var", "wbr", "font", "label",
}

_PATH_SEG = re.compile(r"^([a-zA-Z][\w:-]*)(?:\[(\d+)\])?$")


def normalize_text(text: str) -> str:
    """br 已替换为 \\n；折叠其余空白为单空格。"""
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in text.split("\n")]
    return "\n".join(lines).strip()


def _has_descendant(el: Tag, tags: set) -> bool:
    return any(d.name in tags for d in el.descendants if isinstance(d, Tag))


def _text_with_br(el: Tag) -> str:
    """元素的纯文本，br → \\n。"""
    parts = []
    for node in el.descendants:
        if isinstance(node, NavigableString):
            parts.append(str(node))
        elif getattr(node, "name", None) == "br":
            parts.append("\n")
    return "".join(parts)


def _text_with_img_placeholders(el: Tag) -> str:
    """元素的纯文本，br → \\n，内嵌 `<img>` → {{IMG}}。

    其余内联标签（i/b/sup…）与 elem 路径的 `_text_with_br` 一样摊平成纯文本——
    这是本工作台既有行为，不是本函数引入的损失。
    """
    parts = []
    for node in el.descendants:
        if isinstance(node, NavigableString):
            parts.append(str(node))
        elif getattr(node, "name", None) == "br":
            parts.append("\n")
        elif getattr(node, "name", None) == "img":
            parts.append(f" {IMG_PLACEHOLDER} ")  # 两侧留空格，免得与相邻词粘连
    return normalize_text("".join(parts))


def _nth_text_nodes(el: Tag, skip_subtrees: set) -> list[NavigableString]:
    """DFS 序非空白文本节点（跳过 skip_subtrees 元素子树）。"""
    nodes = []

    def walk(node: Tag):
        for child in node.children:
            if isinstance(child, NavigableString):
                if child.strip():
                    nodes.append(child)
            elif isinstance(child, Tag):
                if child.name in skip_subtrees:
                    continue
                walk(child)

    walk(el)
    return nodes


def _collect_blocks(el: Tag, path: str, blocks: list[dict]):
    """DFS 提取块。blocks 追加 {path, kind, tag, text, text_hash}。"""
    tag = el.name
    if tag in SKIP_TAGS:
        return
    if tag in BLOCK_TAGS:
        _make_block(el, path, blocks)
        return  # 块不嵌套块
    if tag in CONDITIONAL_BLOCK_TAGS:
        direct_texts = [c for c in el.children if isinstance(c, NavigableString) and c.strip()]
        if direct_texts and not _has_descendant(el, BLOCK_LEVEL):
            _make_block(el, path, blocks)
            return  # div 包裹层：直接文本 → 成块；否则深入找子块
        # 无直接文本或含块级 → 深入
    for child in el.children:
        if not (isinstance(child, Tag) and child.name not in SKIP_TAGS):
            continue
        sibling_n = 1
        for prev in el.children:
            if prev is child:
                break
            if isinstance(prev, Tag) and prev.name == child.name:
                sibling_n += 1
        _collect_blocks(child, f"{path}/{child.name}[{sibling_n}]", blocks)


def _make_block(el: Tag, path: str, blocks: list[dict]):
    if _has_descendant(el, MIXED_TRIGGER):
        triggers = {d.name for d in el.descendants
                    if isinstance(d, Tag) and d.name in MIXED_TRIGGER}
        if triggers == {"img"}:
            # 内嵌图：整段一个块，图写成 {{IMG}}（图在原位不动，回嵌时插回）
            text = _text_with_img_placeholders(el)
            if text.replace(IMG_PLACEHOLDER, "").strip():
                blocks.append(_mk(path, "mixed", el.name, text, ""))
            return  # 纯图无文字：不产块（这些图由 collect_img_blocks 收）
        # 其它混合内容（ruby/object/audio…）：仍按 DFS 文本节点分段
        nodes = _nth_text_nodes(el, MIXED_TRIGGER)
        for i, node in enumerate(nodes, 1):
            text = normalize_text(str(node))
            if not text:
                continue
            blocks.append(_mk(path, "tn", el.name, text, f"::tn[{i}]"))
    else:
        text = normalize_text(_text_with_br(el))
        if not text:
            return
        blocks.append(_mk(path, "elem", el.name, text, ""))


def _mk(path: str, kind: str, tag: str, text: str, suffix: str) -> dict:
    return {
        "path": path + suffix,
        "kind": kind,
        "tag": tag,
        "text": text,
        "text_hash": hashlib.sha1(text.encode("utf-8")).hexdigest()[:16],
    }


def extract_blocks(xhtml_bytes: bytes) -> list[dict]:
    """从单个 XHTML 文件提取全部文字块（按 DOM 序，列表顺序即顺序）。"""
    text, _ = decode_bytes(xhtml_bytes)
    soup = BeautifulSoup(text, "html.parser")
    body = soup.body or soup.find("html") or soup
    blocks: list[dict] = []
    if body is not None:
        for child in body.children:
            if not (isinstance(child, Tag) and child.name not in SKIP_TAGS):
                continue
            sibling_n = 1
            for prev in body.children:
                if prev is child:
                    break
                if isinstance(prev, Tag) and prev.name == child.name:
                    sibling_n += 1
            _collect_blocks(child, f"body/{child.name}[{sibling_n}]", blocks)
    return blocks


def _el_path(body: Tag, el: Tag) -> str:
    """从 body 出发计算 el 的 nth-of-type 路径。"""
    segs = []
    node = el
    while node is not None and node is not body and getattr(node, "name", None):
        parent = node.parent
        if parent is None:
            break
        if getattr(parent, "name", None) == "[document]":
            break
        idx = 1 + sum(1 for c in parent.children
                      if isinstance(c, Tag) and c.name == node.name
                      and list(parent.children).index(c) < list(parent.children).index(node))
        segs.append(f"{node.name}[{idx}]")
        node = parent
    segs.append("body")
    return "/".join(reversed(segs))


def _resolve_img_src(base_dir: str, src: str) -> str:
    """img src（相对当前文件）解析为 zip/素材相对路径。"""
    from urllib.parse import unquote
    from posixpath import normpath
    src = unquote(src.replace("\\", "/")).split("#")[0].split("?")[0]
    if not src:
        return ""
    if src.startswith(("http://", "https://", "data:")):
        return ""
    if src.startswith("/"):
        return _posix_src(src.lstrip("/"))
    if base_dir:
        return _posix_src(normpath(f"{base_dir}/{src}"))
    return _posix_src(src)


def _posix_src(p: str) -> str:
    return p.replace("\\", "/")


def collect_img_blocks(xhtml_bytes: bytes, base_dir: str = "") -> list[dict]:
    """收集文件内全部 <img> 为图片块（v2：供 OCR 识别 + 图下译文嵌入）。

    块路径 = img 元素路径；img_path = 解析后的相对素材路径；text 初始为空（待 OCR）。
    """
    text, _ = decode_bytes(xhtml_bytes)
    soup = BeautifulSoup(text, "html.parser")
    body = soup.body or soup.find("html") or soup
    blocks = []
    for img in body.find_all("img"):
        src = img.get("src") or img.get("data-src") or ""
        resolved = _resolve_img_src(base_dir, src)
        if not resolved:
            continue
        blocks.append({
            "path": _el_path(body, img),
            "kind": "img",
            "tag": "img",
            "text": "",
            "text_hash": "",
            "img_path": resolved,
        })
    return blocks


def _locate(soup: BeautifulSoup, path: str) -> Optional[Tag]:
    """按路径定位元素。首段为 body 时先定位 body（容忍 <html> 包裹层）。"""
    segs = path.split("/")
    if segs and segs[0] == "body":
        current = soup.body or soup.find("body")
        if current is None:
            return None
        segs = segs[1:]
    else:
        current = soup
    for seg in segs:
        m = _PATH_SEG.match(seg)
        if not m:
            return None
        tag, idx_s = m.group(1), m.group(2)
        idx = int(idx_s) if idx_s else 1
        matches = [c for c in current.children if isinstance(c, Tag) and c.name == tag]
        if idx < 1 or idx > len(matches):
            return None
        current = matches[idx - 1]
    return current if isinstance(current, Tag) else None


def _single_inline_wrap(el: Tag) -> Optional[Tag]:
    """全段单一内联标签包裹启发式：<p><em>t</em></p>、<li><a href>t</a></li>。"""
    children = [c for c in el.children if not (isinstance(c, NavigableString) and not c.strip())]
    if len(children) == 1 and isinstance(children[0], Tag):
        child = children[0]
        if child.name in INLINE_TAGS and not _has_descendant(child, BLOCK_LEVEL | MIXED_TRIGGER):
            return child
    return None


def _text_with_breaks(text: str) -> list:
    """文本 → [NavigableString, <br/>, ...] 序列（\n → <br/>，保留行结构）。"""
    parts = []
    for i, seg in enumerate(text.split("\n")):
        if i > 0:
            br = Tag(name="br")
            br.can_be_empty_element = True  # 序列化为 <br/> 而非 <br></br>
            parts.append(br)
        if seg:
            parts.append(NavigableString(seg))
    return parts


def _embed_into_soup(soup: BeautifulSoup, blocks: list[dict],
                     warn: list | None = None) -> bool:
    """把译文嵌入 soup。返回是否全部成功（False = 调用方应回退原字节）。

    img 块按路径倒序处理：插入 p.trans 会改变后续兄弟的同标签计数，
    倒序保证已处理节点都在未处理节点的"后面"，定位不受影响。
    （mixed 块的路径比它内部的 img 块短，倒序下 img 块先处理，因此 mixed
      重写元素子节点时不会破坏 img 块的定位。）

    warn：可选，收集「非致命」的告警（占位符数不符而跳过某块），不会导致整篇回退。
    """
    blocks = sorted(blocks, key=lambda b: b.get("path", ""), reverse=True)
    for b in blocks:
        if not b.get("translation"):
            continue
        path = b["path"]
        if b.get("kind") == "mixed":
            # 占位块：按 {{IMG}} 切分译文，把原 img 元素插回对应位置
            el = _locate(soup, path)
            if el is None:
                return False
            imgs = el.find_all("img")
            pieces = IMG_PLACEHOLDER_RE.split(b["translation"])
            if len(pieces) != len(imgs) + 1:
                # 模型少写/多写占位符：位置无法确定 → 该块保留原文，
                # **只跳这一块**，不连累同文件其它块（否则整篇回退成英文）
                if warn is not None:
                    warn.append(
                        f"{path}: {{IMG}} 数不符（译文 {len(pieces) - 1} / 原图 {len(imgs)}），"
                        f"该块保留原文")
                continue
            saved = [im.extract() for im in imgs]  # 先摘出来，clear() 才不会连图一起清掉
            el.clear()
            for i, im in enumerate(saved):
                for part in _text_with_breaks(pieces[i]):
                    el.append(part)
                el.append(im)
            for part in _text_with_breaks(pieces[-1]):
                el.append(part)
            continue
        if b.get("kind") == "img":
            # 图片块：定位 img 元素，在其后插入图下译文段落（父为块级则插父后，防嵌套非法）
            el = _locate(soup, path)
            if el is None:
                return False
            parent = el.parent
            p = Tag(name="p")
            p["class"] = "trans"
            p.append(NavigableString(b["translation"]))
            if parent is not None and parent.name in BLOCK_LEVEL and parent.name != "body":
                parent.insert_after(p)
            else:
                el.insert_after(p)
            continue
        tn_idx = None
        if "::tn[" in path:
            base, _, idx_s = path.partition("::tn[")
            tn_idx = int(idx_s.rstrip("]")) - 1
            path = base
        el = _locate(soup, path)
        if el is None:
            return False
        trans = b["translation"]
        if tn_idx is not None:
            nodes = _nth_text_nodes(el, MIXED_TRIGGER)
            if tn_idx >= len(nodes):
                return False
            nodes[tn_idx].replace_with(*_text_with_breaks(trans))
        else:
            wrap = _single_inline_wrap(el)
            if wrap is not None:
                wrap.clear()
                for part in _text_with_breaks(trans):
                    wrap.append(part)
            else:
                el.clear()
                for part in _text_with_breaks(trans):
                    el.append(part)
    return True


# 中文排版覆盖样式（目标语言为中文时注入，中文阅读习惯）
ZH_CSS = """p { text-indent: 2em; line-height: 1.8; margin: 0.5em 0; }
p.trans { text-indent: 2em; }"""


def rebuild_xhtml(xhtml_bytes: bytes, blocks: list[dict],
                  inject_zh_css: bool = False, warn: list | None = None) -> Optional[bytes]:
    """回嵌译文 → 序列化 → XML 良构校验。

    成功返回新字节；任何失败返回 None（调用方回退原字节）。
    inject_zh_css：目标语言为中文时注入首行缩进/行高覆盖样式。
    warn：可选，收集非致命告警（见 _embed_into_soup）。
    """
    import xml.etree.ElementTree as ET

    text, enc = decode_bytes(xhtml_bytes)
    soup = BeautifulSoup(text, "html.parser")
    if not _embed_into_soup(soup, blocks, warn=warn):
        return None
    if inject_zh_css:
        head = soup.head or soup.html
        if head is not None:
            style = soup.new_tag("style")
            style.string = ZH_CSS
            head.append(style)
    out = str(soup)
    try:
        ET.fromstring(out)
    except ET.ParseError:
        return None
    try:
        return out.encode(enc if enc in ("utf-8", "gb18030") else "utf-8", errors="replace")
    except (UnicodeEncodeError, LookupError):
        return out.encode("utf-8", errors="replace")
