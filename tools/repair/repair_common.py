# -*- coding: utf-8 -*-
"""译书后处理修复 —— 共用底座。

只放「多处要用的东西」：路径常量、标题归一化、项目/归档枚举、哈希、备份。
不含任何决策逻辑（决策在 step2/step3）。

不要在这里做归档文件名推导 —— 见 step1_map.py 的说明。
"""
import hashlib
import os
import re
import sqlite3
import sys
import unicodedata

REPAIR_DIR = os.path.dirname(os.path.abspath(__file__))
TRANSLATOR_ROOT = os.path.dirname(os.path.dirname(REPAIR_DIR))   # ...\epub-translator
TOOLS_DIR = os.path.join(TRANSLATOR_ROOT, "tools")
PROJ_DIR = os.path.join(TRANSLATOR_ROOT, "projects")
REPAIR_ROOT = os.path.join(TRANSLATOR_ROOT, "repair")
LIB_ROOT = r"<DRIVE>\02-Books\电子书"

sys.path.insert(0, TRANSLATOR_ROOT)
sys.path.insert(0, TOOLS_DIR)

DONE_MIN_BLOCKS = 500        # 与历史分析口径一致：低于此视为非成品项目

# 下载站/作者垃圾后缀（与 collect_from_manifest.JUNK 同源，这里复制一份避免耦合）
JUNK = re.compile(
    r"\s*[\(\[]\s*(?:z-?library[^)\]]*|1lib[^)\]]*|z-lib[^)\]]*|libgen[^)\]]*|"
    r"hobb[, ]+robin|robin hobb|author unknown|etc\.?)\s*[\)\]]",
    re.I,
)
# 系列编号前缀：`01 - ` / `01 ` / `S1 - ` / `12 `
NUM_PREFIX = re.compile(r"^[Ss]?\d{1,3}\s*[-–—]?\s*")
# （译文）/（EN）等产出后缀
OUT_SUFFIX = re.compile(r"[（(](?:译文|EN|对照|纯译文)[）)]$")


def norm_key(s: str) -> str:
    """标题归一化：用于「项目 src_name ↔ 归档文件名」的模糊匹配。

    刻意做得很激进（只留字母数字和汉字），因为两边的噪声形态差异很大：
    源文件名带下载站括号后缀、归档名带系列编号前缀、还可能有冠词/标点差异。
    激进归一化的代价是可能撞车 —— 所以 step1 会检查歧义并报错，不静默取第一个。
    """
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    # 先剥扩展名再剥产出后缀 —— 顺序不能反：`X（译文）.epub` 的 `.epub` 在括号之后，
    # 先做 OUT_SUFFIX 的 `$` 锚点会匹配不到，key 里会残留「译文epub」。
    s = re.sub(r"\.(?:epub|pdf|azw3?|mobi|txt|djvu)$", "", s.strip(), flags=re.I)
    s = OUT_SUFFIX.sub("", s.strip())
    while True:                                  # 括号后缀可能套好几层
        new = JUNK.sub("", s)
        if new == s:
            break
        s = new
    s = NUM_PREFIX.sub("", s.strip())
    s = s.lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)


def connect_ro(db_path):
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)


def meta_of(pid: str) -> dict:
    db = os.path.join(PROJ_DIR, pid, "state.db")
    if not os.path.exists(db):
        return {}
    conn = connect_ro(db)
    try:
        return dict(conn.execute("SELECT key,value FROM meta"))
    finally:
        conn.close()


def iter_projects(min_blocks: int = DONE_MIN_BLOCKS):
    """枚举已成品的项目：yield (pid, meta)。只读。"""
    if not os.path.isdir(PROJ_DIR):
        return
    for name in sorted(os.listdir(PROJ_DIR)):
        pdir = os.path.join(PROJ_DIR, name)
        if not os.path.isdir(pdir) or name.startswith("_"):
            continue
        db = os.path.join(pdir, "state.db")
        if not os.path.exists(db):
            continue
        try:
            conn = connect_ro(db)
            m = dict(conn.execute("SELECT key,value FROM meta"))
            done = conn.execute(
                "SELECT COUNT(*) FROM blocks WHERE status IN ('done','confirmed')"
            ).fetchone()[0]
            conn.close()
        except Exception:
            continue
        if done >= min_blocks:
            m["_done"] = done
            yield name, m


def iter_archived_books(root: str = LIB_ROOT):
    """枚举书库里所有 `译本/*.epub`。严格 .epub 后缀，排除 .bak-*。"""
    out = []
    for dirpath, _dirnames, filenames in os.walk(root):
        if os.path.basename(dirpath) != "译本":
            continue
        for fn in filenames:
            if fn.lower().endswith(".epub"):
                out.append(os.path.join(dirpath, fn))
    out.sort()
    return out


def series_key(archive_path: str, root: str = LIB_ROOT) -> str:
    """系列 = 归档所在 `译本` 目录的父目录（相对书库根的路径）。"""
    d = os.path.dirname(os.path.dirname(archive_path))
    try:
        return os.path.relpath(d, root)
    except ValueError:
        return d


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def apply_term_map(text: str, mapping: dict) -> str:
    """同步（原子）替换多个术语。

    ⚠️ 这是全方案唯一「一次做错就毁十万段」的函数，两条铁律：

    ① 必须**同时**替换所有术语，不能逐术语调用。因为译名之间存在互换：
       Skill→精技、Wit→原智，而语料里两者恰恰是混用的。若先跑 Skill→精技，
       原本正确的「原智」会被……不，反之：先跑 Wit→原智，则原本是 Skill 误译
       出来的「原智」也一起变成「精技」——顺序不同结果不同，必然出错。

    ② 必须先全部换成哨兵再统一落位，且按长度降序。否则 `法西尔` → `瞻远` 会把
       `法西尔王冠` 打成 `瞻远王冠`（这个方向是对的），但反过来的链式映射
       （瞻远→瞻远家族，瞻远家族→X）会二次命中，把刚写入的新值再改一次。

    哨兵法天然免疫两种经典错误，因此这里**不做**「键值有交集就报错」的防护 ——
    那会误杀 Skill/Wit 这类必需的真互换（实测我第一版就加了这条，被自己的单元
    测试挡下来）：
      · 互换（原智→精技 且 精技→原智）：先全部转哨兵再统一落位，各归其位；
      · 链式（瞻远→瞻远家族、瞻远家族→X）：按长度降序，长键先被吃掉，短路了
        短键对已替换区域的二次命中。
    映射本身是否合理，由 step3_plan 的人审环节负责，不靠这里抛错。
    """
    sent = {}
    for i, k in enumerate(sorted(mapping, key=len, reverse=True)):
        if not k:
            continue
        tok = f"\x00R{i}\x00"               # 哨兵：不含汉字，不会与任何译名冲突
        sent[tok] = mapping[k]
        text = text.replace(k, tok)
    for tok, new in sent.items():
        if tok in text:
            text = text.replace(tok, new)
    return text


def run_dir(runid: str) -> str:
    return os.path.join(REPAIR_ROOT, runid)


def ensure_run_tree(runid: str) -> str:
    base = run_dir(runid)
    for sub in ("state", "review", "backups", "backups/undo", "backups/archive",
                "reports", "plans"):
        os.makedirs(os.path.join(base, sub), exist_ok=True)
    return base
