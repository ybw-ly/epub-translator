# -*- coding: utf-8 -*-
"""
中外对照版 EPUB 构建器
======================

复用 epub-translator 自己的定位/解码函数，把每个已译块输出成
「原文段落 + 译文段落」上下相邻的形式，生成对照阅读本。

不修改原工具的任何文件；只读 state.db 与源 epub，另写一个新 epub。

用法：
    C:\\py\\python.exe tools\\bilingual_build.py <项目目录> [-o 输出路径]
    C:\\py\\python.exe tools\\bilingual_build.py projects\\2cf61bb6

设计说明：
  * 元素路径定位复用 app.epub.extract._locate
  * 块按 path 倒序处理——插入新节点会改变后续兄弟的同标签计数，
    倒序保证已处理节点都在未处理节点的"后面"，定位不受影响
    （与 extract._embed_into_soup 同一策略）
  * 原文元素加 class="src"，插入的译文元素加 class="tgt"
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import zipfile
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

# 把 epub-translator 根目录加进 sys.path 以便复用其函数
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.epub.extract import (  # noqa: E402
    BLOCK_LEVEL,
    _locate,
    _nth_text_nodes,
    _text_with_breaks,
    MIXED_TRIGGER,
)
from app.epub.parse import decode_bytes, is_xhtml  # noqa: E402

MIMETYPE = b"application/epub+zip"

BILINGUAL_CSS = """
/* 中外对照版样式 */
p.src, div.src {
  margin: 0.55em 0 0.15em 0;
  line-height: 1.75;
  text-indent: 0;
  color: #1a1a1a;
  font-family: Georgia, "Times New Roman", serif;
}
p.tgt, div.tgt {
  margin: 0 0 0.85em 0;
  line-height: 1.85;
  text-indent: 2em;
  color: #0b4f7a;
  border-left: 3px solid #cfe3ef;
  padding-left: 0.7em;
}
/* 图片下译文保持普通段落样式 */
p.tgt.trans { border-left: none; text-indent: 2em; color: #333; }
"""


# ----------------------------------------------------------------------
# 核心：把译文以"另起一段"的方式插进 soup
# ----------------------------------------------------------------------
def _path_key(path: str) -> tuple:
    """把 body/div[2]/p[10] 解析成可做数值比较的元组 (2, 10)。

    ⚠️ 不能直接按字符串排序：字典序下 "p[10]" < "p[2]"（'1' < '2'），
    于是"倒序"就不是真正的文档倒序。插入新节点会让 path 里的 p[i]
    索引失效，处理顺序一旦不对，原文/译文就会整体错位。
    """
    import re as _re

    base = path.split("::tn[")[0]
    return tuple(int(x) for x in _re.findall(r"\[(\d+)\]", base))


def embed_bilingual(soup: BeautifulSoup, blocks: list[dict]) -> tuple[int, int]:
    """返回 (成功插入数, 失败数)。就地修改 soup。"""
    ok = fail = 0
    # 按"真实文档倒序"处理：从后往前插入，前面元素的 path 索引才不会失效
    for b in sorted(blocks, key=lambda x: _path_key(x.get("path", "")), reverse=True):
        trans = b.get("translation")
        if not trans:
            continue

        path = b.get("path", "")
        kind = b.get("kind")

        # --- 图片块：图下译文段落 ---
        if kind == "img":
            el = _locate(soup, path)
            if el is None:
                fail += 1
                continue
            p = Tag(name="p")
            p["class"] = ["tgt", "trans"]
            for part in _text_with_breaks(trans):
                p.append(part)
            parent = el.parent
            if parent is not None and parent.name in BLOCK_LEVEL and parent.name != "body":
                parent.insert_after(p)
            else:
                el.insert_after(p)
            ok += 1
            continue

        # --- 文本节点块（混合内容里的第 n 个文本节点）---
        tn_idx = None
        if "::tn[" in path:
            base, _, idx_s = path.partition("::tn[")
            tn_idx = int(idx_s.rstrip("]")) - 1
            path = base

        el = _locate(soup, path)
        if el is None:
            fail += 1
            continue

        if tn_idx is not None:
            # 混合内容：原文本保持，紧随其后追加译文（用分隔符隔开）
            nodes = _nth_text_nodes(el, MIXED_TRIGGER)
            if tn_idx >= len(nodes):
                fail += 1
                continue
            node = nodes[tn_idx]
            node.replace_with(*_text_with_breaks(node.string or ""))
            # 重新取一次节点（replace_with 后位置可能变）
            nodes2 = _nth_text_nodes(el, MIXED_TRIGGER)
            if tn_idx < len(nodes2):
                anchor = nodes2[tn_idx]
                parts = [NavigableString("\n"), NavigableString(trans)]
                for part in reversed(parts):
                    anchor.insert_after(part)
            ok += 1
            continue

        # --- 普通元素块：原文元素保留 + 其后插入译文元素 ---
        src_classes = el.get("class") or []
        if "src" not in src_classes:
            el["class"] = [*src_classes, "src"]

        new_el = Tag(name=el.name)
        new_el["class"] = ["tgt"]
        for part in _text_with_breaks(trans):
            new_el.append(part)
        el.insert_after(new_el)
        ok += 1

    return ok, fail


def rebuild_xhtml_bilingual(raw: bytes, blocks: list[dict]) -> bytes | None:
    """回嵌对照内容 → 序列化 → XML 良构校验。失败返回 None。"""
    import xml.etree.ElementTree as ET

    text, enc = decode_bytes(raw)
    soup = BeautifulSoup(text, "html.parser")
    ok, fail = embed_bilingual(soup, blocks)
    if ok == 0 and fail > 0:
        return None

    head = soup.head or soup.html
    if head is not None:
        style = soup.new_tag("style")
        style.string = BILINGUAL_CSS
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


# ----------------------------------------------------------------------
def load_blocks(db_path: Path) -> dict[str, list[dict]]:
    """zip 条目路径 → 块列表（只含已译块）。"""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT b.file_id, b.path, b.kind, b.tag, b.text, b.translation, b.seq, "
        "       f.path AS fpath "
        "FROM blocks b JOIN files f ON f.id = b.file_id "
        "WHERE b.translation IS NOT NULL AND b.translation != '' "
        "ORDER BY b.file_id, b.seq"
    ).fetchall()
    con.close()

    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r["fpath"], []).append(
            {
                "path": r["path"],
                "kind": r["kind"],
                "tag": r["tag"],
                "text": r["text"],
                "translation": r["translation"],
            }
        )
    return out


def _norm(s: str) -> str:
    import re as _re

    return _re.sub(r"\s+", " ", s or "").strip()


def _verify_pairs(
    z: zipfile.ZipFile, blocks_by_file: dict[str, list[dict]]
) -> tuple[int, int, list[tuple[str, str, str]]]:
    """对照产出里每个 tgt 是否紧跟其对应的 src。返回 (正确, 错误, 样例)。

    这是防"整体错位"的关键校验——错位时 correct 会接近 0 而 bad 上千。
    """
    expect: dict[str, set[str]] = {}
    for blocks in blocks_by_file.values():
        for b in blocks:
            if b.get("translation"):
                expect.setdefault(_norm(b["text"]), set()).add(_norm(b["translation"]))

    ok = bad = 0
    samples: list[tuple[str, str, str]] = []

    for name in z.namelist():
        if not is_xhtml(name) or name not in blocks_by_file:
            continue
        soup = BeautifulSoup(z.read(name), "html.parser")
        if soup.body is None:
            continue
        leaves = [
            e
            for e in soup.body.find_all(["p", "div", "h1", "h2", "h3", "li"])
            if e.get("class") and ("src" in e["class"] or "tgt" in e["class"])
        ]
        for i in range(len(leaves) - 1):
            a, b_ = leaves[i], leaves[i + 1]
            if "src" not in (a.get("class") or []) or "tgt" not in (b_.get("class") or []):
                continue
            st, tt = _norm(a.get_text(" ")), _norm(b_.get_text(" "))
            cand = expect.get(st)
            if cand is None:
                continue
            if tt in cand:
                ok += 1
            else:
                bad += 1
                if len(samples) < 3:
                    samples.append((name, st[:50], tt[:50]))
    return ok, bad, samples


def build(project_dir: Path, out_path: Path | None = None) -> int:
    src = project_dir / "book.epub"
    db = project_dir / "state.db"
    if not src.exists() or not db.exists():
        print(f"[ERR] 找不到 book.epub 或 state.db：{project_dir}")
        return 1

    blocks_by_file = load_blocks(db)
    total_blocks = sum(len(v) for v in blocks_by_file.values())
    out = out_path or (project_dir / "output" / f"{project_dir.name}（中外对照）.epub")
    out.parent.mkdir(parents=True, exist_ok=True)

    print(f"源文件   : {src}")
    print(f"输出     : {out}")
    print(f"已译块   : {total_blocks}（分布在 {len(blocks_by_file)} 个文件）")
    print()

    stats = {"rewritten": 0, "failed": 0, "ok": 0, "fail": 0}
    with zipfile.ZipFile(src, "r") as zin:
        infos = zin.infolist()
        names = set(zin.namelist())
        with zipfile.ZipFile(out, "w") as zout:
            # mimetype 必须第一条目且不压缩
            zi = zipfile.ZipInfo("mimetype", date_time=(2000, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o600 << 16
            zout.writestr(zi, MIMETYPE)

            for info in infos:
                name = info.filename
                if name == "mimetype":
                    continue
                raw = zin.read(name)
                new_raw = None

                if is_xhtml(name) and name in blocks_by_file and blocks_by_file[name]:
                    rebuilt = rebuild_xhtml_bilingual(raw, blocks_by_file[name])
                    if rebuilt is not None:
                        new_raw = rebuilt
                        stats["rewritten"] += 1
                    else:
                        stats["failed"] += 1
                        print(f"  [warn] XHTML 回嵌失败，保留原字节: {name}")

                zi = zipfile.ZipInfo(name, date_time=info.date_time)
                zi.compress_type = info.compress_type
                zi.external_attr = info.external_attr
                zi.create_system = info.create_system
                zi.flag_bits = info.flag_bits & ~0x08
                zout.writestr(zi, new_raw if new_raw is not None else raw)

    # 校验：条目数一致 + mimetype 正常 + 原文/译文配对正确
    with zipfile.ZipFile(out, "r") as z:
        out_names = set(z.namelist())
        mime_ok = z.read("mimetype") == MIMETYPE
        pair_ok, pair_bad, pair_examples = _verify_pairs(z, blocks_by_file)
    entries_ok = out_names >= names

    size = out.stat().st_size / 1048576
    print()
    print(f"重写 XHTML : {stats['rewritten']} 个（失败 {stats['failed']}）")
    print(f"条目一致   : {'✓' if entries_ok else '✗'}")
    print(f"mimetype   : {'✓' if mime_ok else '✗'}")
    print(f"输出大小   : {size:.2f} MB")
    print()
    print(f"对照配对校验: 正确 {pair_ok}  错误 {pair_bad}")
    if pair_bad:
        print("  ✗ 配对错乱！样例：")
        for name, st, tt in pair_examples:
            print(f"     [{name}] 原文 {st!r} → 译文 {tt!r}")
    else:
        print("  ✓ 全部配对正确")
    print()

    ok_all = entries_ok and mime_ok and stats["failed"] == 0 and pair_bad == 0
    print("完成。" if ok_all else "完成（有警告）")
    return 0 if (entries_ok and mime_ok and pair_bad == 0) else 2


def main() -> int:
    ap = argparse.ArgumentParser(description="生成中外对照版 EPUB")
    ap.add_argument("project_dir", help="译书项目目录，如 projects\\2cf61bb6")
    ap.add_argument("-o", "--output", default=None, help="输出 epub 路径")
    args = ap.parse_args()
    p = Path(args.project_dir)
    if not p.is_absolute():
        p = ROOT / p
    return build(p, Path(args.output) if args.output else None)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
