# -*- coding: utf-8 -*-
"""无损合成：mimetype 第一 STORED，其余复用源 ZipInfo 逐条复制原始字节。

重写已译页和相应的 EPUB 3 目录标签；OPF 更新 dc:language + dcterms:modified；
NCX navLabel 与块文本精确匹配则替换。输出 verify 报告。
"""
from __future__ import annotations

import hashlib
import io
import posixpath
from urllib.parse import unquote, urlsplit
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from .extract import extract_blocks, rebuild_xhtml
from .parse import decode_bytes, find_local, is_xhtml

MIMETYPE = b"application/epub+zip"


@dataclass
class BuildResult:
    output_path: str = ""
    ok: bool = False
    error: str = ""
    entries_total: int = 0
    entries_match: bool = False
    mimetype_ok: bool = False
    xhtml_rewritten: int = 0
    xhtml_ok: int = 0          # 良构校验通过的 xhtml 数（含原字节复制的）
    xhtml_failed: list = field(default_factory=list)
    hash_mismatch: list = field(default_factory=list)
    spine_missing: list = field(default_factory=list)
    replaced_blocks: int = 0
    mixed_skipped: list = field(default_factory=list)  # 占位符数不符而保留原文的块
    summary: str = ""

    def as_dict(self) -> dict:
        return {
            "output_path": self.output_path,
            "ok": self.ok,
            "error": self.error,
            "entries_total": self.entries_total,
            "entries_match": self.entries_match,
            "mimetype_ok": self.mimetype_ok,
            "xhtml_rewritten": self.xhtml_rewritten,
            "xhtml_ok": self.xhtml_ok,
            "xhtml_failed": self.xhtml_failed[:10],
            "hash_mismatch": self.hash_mismatch[:10],
            "spine_missing": self.spine_missing[:10],
            "replaced_blocks": self.replaced_blocks,
            "mixed_skipped": self.mixed_skipped,
            "summary": self.summary,
        }


def _hash(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _target_lang_for(current: str) -> str:
    base = (current or "").lower().split("-")[0]
    if base in ("en", "eng"):
        return "zh-CN"
    if base in ("zh", "chi", "zho"):
        return "en"
    return "zh-CN"


def _encode(soup: BeautifulSoup, enc: str) -> bytes:
    s = str(soup)
    try:
        return s.encode(enc if enc in ("utf-8", "gb18030") else "utf-8", errors="replace")
    except (UnicodeEncodeError, LookupError):
        return s.encode("utf-8", errors="replace")


def _update_opf(opf_bytes: bytes, target_lang: str) -> bytes | None:
    """更新 dc:language 与 dcterms:modified。无变化返回 None。"""
    text, enc = decode_bytes(opf_bytes)
    soup = BeautifulSoup(text, "html.parser")
    changed = False
    md = soup.find("metadata")
    if md is not None:
        lang_el = find_local(md, "language")
        if lang_el and lang_el[0].get_text(strip=True):
            lang_el[0].string = target_lang
            changed = True
        for m in md.find_all("meta"):
            prop = (m.get("property") or m.get("name") or "").lower()
            if prop == "dcterms:modified":
                stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if m.has_attr("content"):
                    m["content"] = stamp
                if m.has_attr("property") or not m.has_attr("content"):
                    m.string = stamp
                changed = True
                break
    return _encode(soup, enc) if changed else None


def _translated_labels(rows: list[dict]) -> dict[str, str]:
    """只复用有唯一译法的完整文本。占位符与拆分的混排文本不作标签。"""
    choices: dict[str, set[str]] = {}
    for row in rows:
        original = (row.get("text") or "").strip()
        translated = (row.get("translation") or "").strip()
        if not original or not translated or "{{" in translated or "{{" in original:
            continue
        choices.setdefault(original, set()).add(translated)
    return {k: next(iter(v)) for k, v in choices.items() if len(v) == 1}


def _replace_label(el, lookup: dict[str, str]) -> bool:
    """只改唯一文本节点，保留内联元素、属性与链接。"""
    texts = []
    def collect(node):
        for child in node.childNodes:
            if child.nodeType == Node.ELEMENT_NODE:
                if child.localName in ("img", "svg", "math", "br", "script", "style"):
                    texts.append(None)
                else:
                    collect(child)
            elif child.nodeType == Node.TEXT_NODE and child.data.strip():
                texts.append(child)
    collect(el)
    if len(texts) != 1 or texts[0] is None:
        return False
    node = texts[0]
    original = node.data.strip()
    translated = lookup.get(original)
    if not translated or original == translated:
        return False
    node.data = node.data.replace(original, translated, 1)
    return True


def _update_ncx(ncx_bytes: bytes, block_lookup: dict) -> bytes | None:
    """EPUB 2 的元素名与属性区分大小写，不可用 HTML 解析器序列化。"""
    if not block_lookup:
        return None
    try:
        doc = minidom.parseString(ncx_bytes)
    except (ExpatError, ValueError, LookupError):
        return None
    with doc:
        changed = False
        for label in doc.getElementsByTagNameNS("*", "navLabel"):
            for el in label.getElementsByTagNameNS("*", "text"):
                changed |= _replace_label(el, block_lookup)
        return doc.toxml(encoding="utf-8") if changed else None


def _page_labels(raw: bytes, name: str, labels: dict, language: str,
                 translated_page: bool = False) -> bytes | None:
    """按链接所在文件解析相对路径。只改本书内明确指向已译页的目录。"""
    if not translated_page and (not labels or b"nav" not in raw):
        return None
    try:
        doc = minidom.parseString(raw)
    except (ExpatError, ValueError, LookupError):
        return None
    with doc:
        root = doc.documentElement
        if root.localName != "html":
            return None
        changed = False
        if translated_page:
            for head in root.getElementsByTagNameNS("*", "head"):
                for title in head.getElementsByTagNameNS("*", "title"):
                    changed |= _replace_label(title, labels.get(name, {}))
        if not root.getElementsByTagNameNS("*", "base"):
            for nav in root.getElementsByTagNameNS("*", "nav"):
                kind = nav.getAttributeNS("http://www.idpf.org/2007/ops", "type")
                if "toc" not in kind.split() and "doc-toc" not in nav.getAttribute("role").split():
                    continue
                for a in nav.getElementsByTagNameNS("*", "a"):
                    href = a.getAttribute("href").strip()
                    if not href:
                        continue
                    ancestor = a
                    while ancestor.nodeType == Node.ELEMENT_NODE and not ancestor.hasAttribute("xml:base"):
                        ancestor = ancestor.parentNode
                    if ancestor.nodeType == Node.ELEMENT_NODE:
                        continue
                    try:
                        url = urlsplit(href)
                    except ValueError:
                        continue
                    if url.scheme or url.netloc or url.path.startswith("/"):
                        continue
                    path = posixpath.normpath(posixpath.join(posixpath.dirname(name),
                                                             unquote(url.path))) if url.path else name
                    if _replace_label(a, labels.get(path, {})):
                        a.setAttribute("xml:lang", language)
                        if a.hasAttribute("lang"):
                            a.setAttribute("lang", language)
                        changed = True
        if translated_page and language:
            root.setAttribute("xml:lang", language)
            if root.hasAttribute("lang"):
                root.setAttribute("lang", language)
            changed = True
        return doc.toxml(encoding="utf-8") if changed else None


def _verify(out_zip: zipfile.ZipFile, src_zip: zipfile.ZipFile,
            orig_names: set, xhtml_rewritten: set, ncx_path: str) -> dict:
    """verify 报告：条目集 / mimetype / 良构 / 哈希 / spine。"""
    report = {"entries_match": False, "mimetype_ok": False, "xhtml_ok": 0,
              "xhtml_failed": [], "hash_mismatch": [], "spine_missing": []}
    new_names = out_zip.namelist()

    # 条目集合：与源一致（含 mimetype；源缺则补），且 mimetype 在 index 0
    report["entries_match"] = (
        set(new_names) == orig_names | {"mimetype"}
        and len(new_names) == len(orig_names | {"mimetype"})
        and new_names[0] == "mimetype"
    )

    # mimetype 合规
    mt_info = out_zip.getinfo("mimetype")
    report["mimetype_ok"] = (
        mt_info.compress_type == zipfile.ZIP_STORED
        and out_zip.read("mimetype") == MIMETYPE
    )

    # 重写过的 xhtml 良构
    for name in xhtml_rewritten:
        try:
            ET.fromstring(out_zip.read(name))
            report["xhtml_ok"] += 1
        except Exception:
            report["xhtml_failed"].append(name)

    # 未重写条目哈希与源一致（mimetype 除外）
    for name in new_names:
        if name == "mimetype" or name in xhtml_rewritten:
            continue
        if name in orig_names and _hash(out_zip.read(name)) != _hash(src_zip.read(name)):
            report["hash_mismatch"].append(name)

    # spine 完整性：container → OPF → spine itemref hrefs 存在
    try:
        root = ET.fromstring(out_zip.read("META-INF/container.xml"))
        opf = next((rf.get("full-path", "") for rf in root.iter() if rf.tag.endswith("rootfile")), "")
        if not opf:
            report["spine_missing"].append("container.xml 无 rootfile")
        elif opf not in new_names:
            report["spine_missing"].append(f"OPF 缺失: {opf}")
        else:
            opf_tree = ET.fromstring(out_zip.read(opf))
            # manifest href → 条目
            opf_dir = opf.rsplit("/", 1)[0] + "/" if "/" in opf else ""
            hrefs = []
            for item in opf_tree.iter():
                if item.tag.endswith("}item") or item.tag == "item":
                    hrefs.append(item.get("href", ""))
            for href in hrefs:
                abs_path = href.replace("\\", "/")
                if abs_path.startswith("/"):
                    abs_path = abs_path.lstrip("/")
                else:
                    from posixpath import normpath
                    abs_path = normpath(opf_dir + abs_path)
                # OPF 里的 href 常带百分号编码（如空格写作 %20），而 zip 条目名是
                # 字面字符。不解码会把本来存在的资源误判成缺失 → 合成被误拒。
                if abs_path not in new_names:
                    from urllib.parse import unquote
                    decoded = unquote(abs_path)
                    if decoded in new_names:
                        continue
                if abs_path not in new_names:
                    report["spine_missing"].append(f"{abs_path}（href={href}）")
    except Exception as e:  # noqa: BLE001
        report["spine_missing"].append(f"container 解析失败: {e}")

    return report


def build_epub(
    epub_path: str | Path,
    blocks_by_file: dict[str, list[dict]],   # zip 条目路径 → 已译块列表（translation 非空）
    target_lang: str = "",
    current_lang: str = "",
    output_path: str | Path = "",
    ncx_path: str = "",
) -> BuildResult:
    """合成翻译本。同步明确匹配的目录和标题，其他非元数据文件原字节复制。"""
    res = BuildResult()
    src = Path(epub_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}（译文）.epub")
    if src.resolve() == out.resolve() or (src.exists() and out.exists() and src.samefile(out)):
        res.error = res.summary = "输出路径不能与原书相同"
        return res
    out.parent.mkdir(parents=True, exist_ok=True)
    tgt = target_lang or _target_lang_for(current_lang)
    res.output_path = str(out)

    try:
        with zipfile.ZipFile(src, "r") as zin:
            infos = zin.infolist()
            orig_names = set(zin.namelist())
            res.entries_total = len(infos)
            if "mimetype" not in orig_names:
                orig_names.add("mimetype")

            labels = {name: _translated_labels(rows)
                      for name, rows in blocks_by_file.items() if name in orig_names and rows}
            block_lookup = _translated_labels([row for name in labels for row in blocks_by_file[name]])

            xhtml_rewritten: set[str] = set()
            res.replaced_blocks = sum(len(v) for v in blocks_by_file.values())

            with zipfile.ZipFile(out, "w") as zout:
                # 1. mimetype 强制第一条目
                zi_mime = zipfile.ZipInfo("mimetype", date_time=(2000, 1, 1, 0, 0, 0))
                zi_mime.compress_type = zipfile.ZIP_STORED
                zi_mime.external_attr = 0o600 << 16
                zout.writestr(zi_mime, MIMETYPE)

                # 2. 其余条目
                for info in infos:
                    name = info.filename
                    if name == "mimetype":
                        continue
                    raw = zin.read(name)
                    new_raw: bytes | None = None

                    if is_xhtml(name) and name in blocks_by_file and blocks_by_file[name]:
                        warn: list = []
                        rebuilt = rebuild_xhtml(raw, blocks_by_file[name],
                                                inject_zh_css=tgt.startswith("zh"),
                                                warn=warn)
                        if rebuilt is not None:
                            rows = blocks_by_file[name]
                            translated = {r["path"] for r in rows if (r.get("translation") or "").strip()}
                            complete = bool(translated) and not warn and all(
                                b["path"] in translated for b in extract_blocks(raw))
                            new_raw = _page_labels(rebuilt, name, labels, tgt, complete) or rebuilt
                            xhtml_rewritten.add(name)
                        else:
                            res.xhtml_failed.append(name)
                        for w in warn:
                            res.mixed_skipped.append(f"{name}｜{w}")
                    elif is_xhtml(name):
                        new_raw = _page_labels(raw, name, labels, tgt)
                        if new_raw is not None:
                            xhtml_rewritten.add(name)
                    elif name.lower().endswith(".opf"):
                        new_raw = _update_opf(raw, tgt)
                        if new_raw is not None:
                            xhtml_rewritten.add(name)
                    elif ncx_path and name == ncx_path:
                        new_raw = _update_ncx(raw, block_lookup)
                        if new_raw is not None:
                            xhtml_rewritten.add(name)

                    zi = zipfile.ZipInfo(name, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zi.external_attr = info.external_attr
                    zi.create_system = info.create_system
                    zi.flag_bits = info.flag_bits & ~0x08
                    zout.writestr(zi, new_raw if new_raw is not None else raw)

            # 3. verify
            with zipfile.ZipFile(out, "r") as zout, zipfile.ZipFile(src, "r") as zsrc:
                rep = _verify(zout, zsrc, orig_names, xhtml_rewritten, ncx_path)

        res.entries_match = rep["entries_match"]
        res.mimetype_ok = rep["mimetype_ok"]
        res.xhtml_rewritten = len(xhtml_rewritten)
        res.xhtml_ok = rep["xhtml_ok"]          # 之前漏了这行，报告里永远是 0
        # 合并：build 循环收集的失败 + verify 发现的失败（去重保序）
        res.xhtml_failed = list(dict.fromkeys(res.xhtml_failed + rep["xhtml_failed"]))
        res.hash_mismatch = rep["hash_mismatch"]
        res.spine_missing = rep["spine_missing"]
        res.ok = (
            res.entries_match and res.mimetype_ok
            and not res.xhtml_failed and not res.hash_mismatch and not res.spine_missing
        )
        res.summary = (
            f"条目 {res.entries_total}｜mimetype {'✓' if res.mimetype_ok else '✗'}｜"
            f"重写文件 {len(xhtml_rewritten)}｜替换块 {res.replaced_blocks}｜"
            f"xhtml 失败 {len(res.xhtml_failed)}｜哈希不一致 {len(res.hash_mismatch)}"
            + (f"｜占位块保留原文 {len(res.mixed_skipped)}" if res.mixed_skipped else "")
        )
        return res
    except Exception as e:  # noqa: BLE001
        res.ok = False
        res.error = str(e)
        return res
