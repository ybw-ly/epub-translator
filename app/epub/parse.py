# -*- coding: utf-8 -*-
"""EPUB 结构解析：zipfile + BeautifulSoup（html.parser），无外部依赖。

解析链路：container.xml → OPF(manifest/spine/metadata/toc) → NCX。
条目路径原样保留（zip 条目名），所有相对引用天然正确。
"""
from __future__ import annotations

import re
import warnings
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

XHTML_EXT = (".xhtml", ".html", ".htm")
IMAGE_MIME_PREFIX = ("image/",)
FONT_MIME = ("font/", "application/font", "application/vnd.ms-opentype", "application/x-font")
NCX_MIME = "application/x-dtbncx+xml"

_GARBAGE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f�]")


class EpubError(Exception):
    """EPUB 结构错误（非标准/加密/损坏）。"""


@dataclass
class EpubMeta:
    title: str = ""
    language: str = ""
    version: str = "2.0"
    opf_path: str = ""
    cover_path: str = ""      # zip 条目路径
    ncx_path: str = ""
    nav_path: str = ""        # EPUB3 nav.xhtml（如有）
    spine: list[str] = field(default_factory=list)   # zip 条目路径，阅读顺序
    manifest: dict = field(default_factory=dict)     # id -> (href_abs, media_type)


@dataclass
class ParsedEpub:
    meta: EpubMeta
    entries: list[zipfile.ZipInfo]   # 全部 zip 条目（保持原顺序）
    encrypted: list[str]             # 被加密的条目路径


def _posix(p: str) -> str:
    return p.replace("\\", "/")


def _resolve(base_dir: str, href: str) -> str:
    """OPF href 相对其所在目录解析为 zip 条目路径（posix，统一去前导斜杠）。"""
    href = unquote(href.replace("\\", "/")).split("#")[0]
    if href.startswith("/"):
        return _posix(href.lstrip("/"))
    if base_dir:
        from posixpath import normpath
        return _posix(normpath(f"{base_dir}/{href}"))
    return _posix(href)


def find_local(soup: BeautifulSoup, local_name: str) -> list:
    """按标签本地名查找（忽略命名空间前缀 dc:title 与大小写 navPoint）。"""
    return [t for t in soup.find_all(True)
            if t.name.split(":")[-1].lower() == local_name.lower()]


def decode_bytes(data: bytes) -> tuple[str, str]:
    """文件字节解码：utf-8 → gb18030 → latin-1 兜底。返回 (文本, 实际编码)。"""
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def entry_name_ok(name: str) -> bool:
    """条目名可读性检测（防御 2007 年前 GBK 无 UTF-8 flag 的 zip）。"""
    return not _GARBAGE_RE.search(name)


def is_xhtml(path: str) -> bool:
    return path.lower().endswith(XHTML_EXT)


def is_image(path: str, media_type: str = "") -> bool:
    if media_type.startswith(IMAGE_MIME_PREFIX):
        return True
    return path.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".bmp", ".tif", ".tiff"))


def guess_kind(path: str, media_type: str = "") -> str:
    p = path.lower()
    if is_xhtml(path):
        return "xhtml"
    if is_image(path, media_type):
        return "image"
    if media_type.startswith(FONT_MIME) or p.endswith((".ttf", ".otf", ".woff", ".woff2")):
        return "font"
    if p.endswith((".css",)):
        return "css"
    return "other"


def parse_epub(epub_path: str | Path) -> ParsedEpub:
    """解析 epub 结构。失败抛 EpubError。"""
    try:
        zf = zipfile.ZipFile(epub_path, "r")
    except (zipfile.BadZipFile, OSError) as e:
        raise EpubError(f"无法打开 epub：{e}") from e

    with zf:
        names = zf.namelist()
        entries = [zf.getinfo(n) for n in names]

        # 1. mimetype 检查（宽容：只提示，不阻断）
        if names and names[0].lower() == "mimetype":
            mt = zf.read("mimetype")[:64]
            if b"epub" not in mt.lower():
                raise EpubError("mimetype 不是 application/epub+zip，非标准 EPUB")

        # 2. container.xml → OPF
        if "META-INF/container.xml" not in names:
            # 一些老书容器路径大小写不同
            cand = [n for n in names if n.lower().endswith("container.xml")]
            if not cand:
                raise EpubError("缺少 META-INF/container.xml，非标准 EPUB")
            container_name = cand[0]
        else:
            container_name = "META-INF/container.xml"

        try:
            container_xml = decode_bytes(zf.read(container_name))[0]
        except KeyError:
            raise EpubError("无法读取 container.xml")

        soup = BeautifulSoup(container_xml, "html.parser")
        rootfiles = soup.find_all("rootfile")
        if not rootfiles or not rootfiles[0].get("full-path"):
            raise EpubError("container.xml 中没有 rootfile/full-path")
        opf_path = _posix(rootfiles[0]["full-path"])

        # 3. 加密检测
        encrypted = []
        if "META-INF/encryption.xml" in names:
            try:
                enc = BeautifulSoup(decode_bytes(zf.read("META-INF/encryption.xml"))[0], "html.parser")
                for enc_item in enc.find_all("encrypteddata") or []:
                    c_ref = enc_item.find("cipherreference", recursive=False)
                    if c_ref and c_ref.get("uri"):
                        encrypted.append(_posix(c_ref["uri"]))
            except Exception:
                pass

        # 4. OPF
        try:
            opf_bytes = zf.read(opf_path)
        except KeyError:
            raise EpubError(f"OPF 不存在：{opf_path}")
        opf_text, _ = decode_bytes(opf_bytes)
        opf_soup = BeautifulSoup(opf_text, "html.parser")
        opf_dir = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""

        meta = EpubMeta(opf_path=opf_path)
        pkg = opf_soup.find("package")
        if pkg and pkg.get("version"):
            meta.version = pkg["version"]

        md = opf_soup.find("metadata")
        if md:
            title_el = find_local(md, "title")
            if title_el and title_el[0].get_text(strip=True):
                meta.title = title_el[0].get_text(strip=True)
            lang_el = find_local(md, "language")
            if lang_el and lang_el[0].get_text(strip=True):
                meta.language = lang_el[0].get_text(strip=True).strip().lower()
            # cover: <meta name="cover" content="cover-image"/>
            for m in md.find_all("meta"):
                if m.get("name", "").lower() == "cover" and m.get("content"):
                    meta.cover_id = m["content"]

        # manifest
        manifest: dict[str, tuple[str, str]] = {}
        for item in opf_soup.find_all("item"):
            iid = item.get("id")
            href = item.get("href")
            if not iid or not href:
                continue
            abs_path = _resolve(opf_dir, href)
            manifest[iid] = (abs_path, (item.get("media-type") or "").lower())

        # spine
        spine_el = opf_soup.find("spine")
        ncx_id = ""
        if spine_el:
            ncx_id = spine_el.get("toc", "")
            for ref in spine_el.find_all("itemref"):
                iid = ref.get("idref")
                if iid and iid in manifest:
                    meta.spine.append(manifest[iid][0])

        # ncx / nav
        for iid, (abs_path, mt) in manifest.items():
            if mt == NCX_MIME or abs_path.lower().endswith(".ncx"):
                meta.ncx_path = abs_path
            elif iid == ncx_id:
                meta.ncx_path = abs_path
        if not meta.ncx_path:
            meta.ncx_path = next((abs_path for abs_path, mt in manifest.values() if abs_path.lower().endswith(".ncx")), "")
        nav_cand = [abs_path for abs_path, mt in manifest.values() if abs_path.lower().endswith("nav.xhtml")]
        if nav_cand:
            meta.nav_path = nav_cand[0]

        # cover 图片
        cover_id = getattr(meta, "cover_id", "")
        if cover_id and cover_id in manifest:
            meta.cover_path = manifest[cover_id][0]
        else:
            for iid, (abs_path, mt) in manifest.items():
                if abs_path.lower().endswith("cover.jpg") or abs_path.lower().endswith("cover.png"):
                    meta.cover_path = abs_path
                    break
        if not meta.cover_path:
            # 常见约定：spine 首文件里 <svg><image href="..."/>
            if meta.spine:
                try:
                    first = decode_bytes(zf.read(meta.spine[0]))[0]
                    fsoup = BeautifulSoup(first, "html.parser")
                    svg_img = fsoup.find("image")
                    if svg_img and svg_img.get("href"):
                        meta.cover_path = _resolve(meta.spine[0].rsplit("/", 1)[0] if "/" in meta.spine[0] else "", svg_img["href"])
                except Exception:
                    pass

        meta.manifest = manifest

    return ParsedEpub(meta=meta, entries=entries, encrypted=encrypted)


def parse_ncx(ncx_path: str, zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    """解析 NCX，返回 [(层级, 标题文本)]。"""
    try:
        text, _ = decode_bytes(zf.read(ncx_path))
    except KeyError:
        return []
    soup = BeautifulSoup(text, "html.parser")
    out = []
    for nav_point in find_local(soup, "navpoint"):
        label = find_local(nav_point, "navlabel")
        t_el = find_local(label[0], "text") if label else []
        t = t_el[0].get_text(" ", strip=True) if t_el else ""
        if t:
            out.append((nav_point.get("playorder") or "", t))
    return out


def parse_ncx_tree(ncx_path: str, zf: zipfile.ZipFile) -> list[tuple[str, str, int, int, str]]:
    """解析 NCX 为层级树。返回 [(id, title, level, parent_idx, href)]，depth-first。

    parent_idx 为 out 列表内索引（0=根）；href 为 content src（相对 NCX 目录）。
    独立功能：左侧「目录导航」栏读取原文件目录结构用。
    """
    try:
        text, _ = decode_bytes(zf.read(ncx_path))
    except KeyError:
        return []
    soup = BeautifulSoup(text, "html.parser")
    out: list[tuple[str, str, int, int, str]] = []

    def walk(points, level: int, parent: int):
        for nav_point in points:
            label = find_local(nav_point, "navlabel")
            t_el = find_local(label[0], "text") if label else []
            t = t_el[0].get_text(" ", strip=True) if t_el else ""
            if not t:
                continue
            nid = nav_point.get("id") or f"n{len(out) + 1}"
            href = ""
            content = find_local(nav_point, "content")
            if content:
                href = content[0].get("src") or ""
            idx = len(out)
            out.append((nid, t, level, parent, href))
            children = [c for c in nav_point.children
                        if isinstance(c, Tag) and c.name.split(":")[-1].lower() == "navpoint"]
            walk(children, level + 1, idx)

    navmap = None
    for c in soup.find_all(True):
        if c.name and c.name.split(":")[-1].lower() == "navmap":
            navmap = c
            break
    if navmap is None:
        return []
    top = [c for c in navmap.children
           if isinstance(c, Tag) and c.name.split(":")[-1].lower() == "navpoint"]
    walk(top, 1, 0)
    return out


def parse_nav_tree(xhtml_bytes: bytes) -> list[tuple[str, str, int, int]]:
    """解析 EPUB3 nav.xhtml 的 toc 导航为层级树。返回 [(href, title, level, parent_idx)]。"""
    text, _ = decode_bytes(xhtml_bytes)
    soup = BeautifulSoup(text, "html.parser")
    out: list[tuple[str, str, int, int]] = []

    def walk(ol, level: int, parent: int):
        for li in ol.find_all("li", recursive=False):
            a = li.find("a", recursive=False)
            title = a.get_text(" ", strip=True) if a else li.get_text(" ", strip=True).strip()
            if not title:
                continue
            idx = len(out)
            out.append((a.get("href", "") if a else "", title, level, parent))
            child_ol = li.find("ol", recursive=False)
            if child_ol is not None:
                walk(child_ol, level + 1, idx)

    for nav in soup.find_all("nav"):
        if "toc" in (nav.get("epub:type") or "").lower() or "toc" in (nav.get("type") or "").lower():
            ol = nav.find("ol")
            if ol is not None:
                walk(ol, 1, 0)
                break
    return out


def detect_language(text_sample: str) -> tuple[str, str]:
    """按文本字符比例判定源语言。返回 (src_lang, 建议目标语言)。

    src: 'en' | 'zh' | 'other'；目标: 'zh-CN' | 'en'。
    """
    if not text_sample:
        return "other", "zh-CN"
    han = sum(1 for c in text_sample if "一" <= c <= "鿿")
    latin = sum(1 for c in text_sample if c.isascii() and c.isalpha())
    total = max(len(text_sample), 1)
    han_ratio = han / total
    latin_ratio = latin / total
    if han_ratio > 0.15:
        return "zh", "en"
    if latin_ratio > 0.6:
        return "en", "zh-CN"
    return "other", "zh-CN"
