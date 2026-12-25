# -*- coding: utf-8 -*-
"""缓存清理：`source/` 与源书副本都属于「翻译进行中」，成品与译文永久保留。

规则（2026-10-14 用户定）：

1. 大扫除：所有项目删 `source/`；源书副本只在**原件还在书库**或**已出成品**时删
   —— 两样都不满足时它是唯一输入，保留并如实报告。
2. 以后：合成成功后自动清该项目（同上），`state.db`（译文）与 `output/`（成品）永远保留。
   译文留着是因为重合成/换排版不用再花一次 API 钱。
3. `source/` 随时能重建（见 `ensure_source` / `ensure_one_image`）：
   - epub/azw3：从 `book.epub` 重新解压（防 zip slip，规则同导入器）
   - pdf：建目录即可；页图 `pages/pNNN.png` 由 OCR 通路惰性渲染
     （`vision.runner._ensure_image_bytes`），嵌入图 `images/*` 由本模块按页重提，
     文件名与导入时同一规则（`p{页号:04d}_i{序号}.{ext}`），所以能对上 `img_path`。
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path

from .config import PROJECTS_DIR, get_settings
from .epub.parse import entry_name_ok, parse_epub
from . import db

# 书库里认识的电子书后缀（用于判断"原件还在不在"）
_BOOK_SUFFIXES = (".epub", ".pdf", ".azw3", ".mobi", ".azw", ".chm", ".fb2",
                  ".rtf", ".djvu", ".txt", ".docx")

_index_cache: set[str] | None = None


_library_paths: dict[str, list[Path]] = {}


class ProjectBusy(RuntimeError):
    pass


class ActivityUnknown(RuntimeError):
    pass


def project_dir(pid: str) -> Path:
    base = PROJECTS_DIR.resolve()
    if (not isinstance(pid, str) or not pid or pid in (".", "..")
            or Path(pid).name != pid or ":" in pid or "\\" in pid
            or pid.endswith((" ", ".")) or "/" in pid):
        raise ValueError("无效项目标识")
    result = base / pid
    if result.resolve() != result:
        raise ValueError("项目路径已改变")
    return result


def _inside(base, name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("资源名无效")
    parts = name.split("/")
    if any(not part or part in (".", "..") or part.endswith((" ", ".")) for part in parts):
        raise ValueError("资源必须是包内相对路径")
    base = base.absolute()
    target = base.joinpath(*parts)
    if target.resolve() != target or not target.resolve().is_relative_to(base):
        raise ValueError("资源不在项目目录")
    return target


def image_path(pdir: Path, name: str) -> Path:
    if pdir.resolve() != project_dir(pdir.name):
        raise ValueError("图片项目位置不符")
    path = _inside(pdir / "source", name)
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".jfif", ".gif", ".webp",
                                   ".bmp", ".avif", ".svg", ".tif", ".tiff", ".jp2", ".heic"}:
        raise ValueError("不是支持的图片")
    return path


def _ready_output(pdir):
    """Only an independently readable output can justify dropping a source book."""
    directory = pdir / "output"
    if directory.resolve() != directory or not directory.is_dir():
        return False
    for file in directory.glob("*.epub"):
        try:
            if not file.is_file() or file.resolve() != file:
                continue
            parsed = parse_epub(file)
            if parsed.encrypted or not parsed.meta.spine:
                continue
            with zipfile.ZipFile(file) as z:
                names = set(z.namelist())
                if len(names) != len(z.infolist()) or not all(p in names for p in parsed.meta.spine):
                    continue
                if (z.read("mimetype") == b"application/epub+zip"
                        and "META-INF/container.xml" in z.namelist()
                        and any(n.lower().endswith(".opf") for n in z.namelist())
                        and any(n.lower().endswith((".html", ".xhtml")) for n in z.namelist())
                        and z.testzip() is None):
                    return True
        except Exception:  # failed validation never authorizes deletion
            continue
    return False


def _copies_present(pdir, books):
    """Cached basenames are hints only. Confirm an independent identical file."""
    name = _src_name(pdir)
    if not books or not original_in_library(name):
        return False
    def signature(p):
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(block)
        return h.digest()
    for book in books:
        matched = False
        for copy in _library_paths.get(name.lower(), ()):
            try:
                if (not copy.is_file() or copy.resolve().is_relative_to(pdir)
                        or copy.samefile(book) or copy.stat().st_size != book.stat().st_size):
                    continue
                if signature(copy) == signature(book):
                    matched = True
                    break
            except OSError:
                continue
        if not matched:
            return False
    return True


def _guard_clean(pid: str, **kwargs):
    from contextlib import ExitStack
    with ExitStack() as stack:
        try:
            from .tasks import manager
            ok = stack.enter_context(manager.recovery_slot(pid))
        except Exception as exc:
            raise ActivityUnknown("无法确认任务状态，已跳过清理") from exc
        if not ok:
            raise ProjectBusy("项目正在运行或恢复，已跳过清理")
        return _clean_project(pid, **kwargs)


def dir_size(path: Path) -> int:
    """目录/文件占用的字节数（只读，不跟随链接）。"""
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def book_files(pdir: Path) -> list[Path]:
    """项目的源书副本（book.epub / book.pdf / …）。"""
    return [p for p in pdir.glob("book.*") if p.is_file() and p.suffix.casefold() in _BOOK_SUFFIXES and p.resolve() == p.absolute()]


def has_output(pdir: Path) -> bool:
    out = pdir / "output"
    return out.is_dir() and any(out.glob("*.epub"))


def book_present(pdir: Path) -> bool:
    return bool(book_files(pdir))


def source_present(pdir: Path) -> bool:
    return (pdir / "source").is_dir()


def is_cleaned(pdir: Path) -> bool:
    """源文件与 source/ 都没了 = 只剩译文与成品。"""
    return not book_present(pdir) and not source_present(pdir)


# ---------------- 书库索引（判断原件是否还在） ----------------

def library_index(refresh: bool = False) -> set[str]:
    """书库里所有电子书文件名（小写）。首次扫描后缓存。"""
    global _index_cache, _library_paths
    if _index_cache is not None and not refresh:
        return _index_cache
    names: set[str] = set()
    paths = {}
    s = get_settings()
    dirs = list(s.get("library_dirs") or [])
    if s.get("library_dir"):
        dirs.append(s["library_dir"])
    for d in dict.fromkeys(dirs):
        p = Path(d)
        if not p.is_dir():
            continue
        for f in p.rglob("*"):
            if f.is_file() and f.suffix.lower() in _BOOK_SUFFIXES:
                names.add(f.name.lower())
                paths.setdefault(f.name.lower(), []).append(f)
    _library_paths = paths
    _index_cache = names
    return names


def original_in_library(src_name: str) -> bool:
    return bool(src_name) and src_name.lower() in library_index()


def _src_name(pdir: Path) -> str:
    try:
        conn = db.connect(pdir / "state.db", db.READONLY)
        name = db.get_meta(conn, "src_name", "") or ""
        conn.close()
        return str(name)
    except Exception:
        return ""


# ---------------- 清理 ----------------

def clean_project(pid: str, drop_source: bool = True, drop_book: bool = True,
                  drop_state: bool = False, force_book: bool = False) -> dict:
    """通过与恢复任务共用的保护槽，避免检查后有新任务进入。"""
    project_dir(pid)
    return _guard_clean(pid, drop_source=drop_source, drop_book=drop_book,
                        drop_state=drop_state, force_book=force_book)


def _clean_project(pid, drop_source, drop_book, drop_state, force_book):
    """清一个项目的中间态。返回 {freed, dropped, kept, book_reason}。

    - 永远保留：`output/`（成品）、`cover.jpg`
    - `state.db`（译文）默认保留；`drop_state=True` 才删
    - 源书副本：`force_book` 或**已有成品**或**原件还在书库**时才删，否则保留
    """
    pdir = project_dir(pid)
    res = {"pid": pid, "source_freed": 0, "book_freed": 0, "state_freed": 0,
           "freed": 0, "dropped": [], "kept": [], "book_reason": ""}
    if not pdir.is_dir():
        res["book_reason"] = "项目不存在"
        return res

    for name in ("source", "state.db", "state.db-wal", "state.db-shm", "output"):
        _inside(pdir, name)
    if drop_source and source_present(pdir):
        size = dir_size(pdir / "source")
        shutil.rmtree(_inside(pdir, "source"))
        res["source_freed"] = size
        res["dropped"].append(f"source/（{size / 1e6:.1f} MB）")

    books = book_files(pdir)
    if books and drop_book:
        reason = ""
        if force_book:
            reason = "强制"
        elif _ready_output(pdir):
            reason = "已有成品"
        elif _copies_present(pdir, books):
            reason = "原件还在书库"
        if reason:
            size = sum(dir_size(b) for b in books)
            for b in books:
                _inside(pdir, b.name).unlink()
            res["book_freed"] = size
            res["dropped"].append(f"源书副本（{size / 1e6:.1f} MB，{reason}）")
        else:
            res["book_reason"] = "未确认原件与有效成品，保留输入"
            res["kept"].append("book.*")
    elif books:
        res["kept"].append("book.*")

    if drop_state and (pdir / "state.db").exists():
        size = sum(dir_size(pdir / n) for n in
                   ("state.db", "state.db-wal", "state.db-shm"))
        for name in ("state.db", "state.db-wal", "state.db-shm"):
            _inside(pdir, name).unlink(missing_ok=True)
        res["state_freed"] = size
        res["dropped"].append(f"state.db 译文（{size / 1e6:.1f} MB）")
    else:
        res["kept"].append("state.db（译文）")

    if has_output(pdir):
        res["kept"].append("output/（成品）")
    res["freed"] = res["source_freed"] + res["book_freed"] + res["state_freed"]
    return res


def clean_all(dry_run: bool = True, drop_book: bool = True) -> dict:
    """全项目大扫除。dry_run=True 只统计不删。有任务在跑的项目跳过。"""
    out = {"projects": 0, "source_freed": 0, "book_freed": 0,
           "book_kept": [], "skipped_busy": [], "errors": []}
    if not PROJECTS_DIR.exists():
        return out
    busy: set[str] = set()
    try:
        from .tasks import manager
        for d in PROJECTS_DIR.iterdir():
            if d.is_dir() and manager.is_running(d.name):
                busy.add(d.name)
    except Exception as exc:
        raise ActivityUnknown("状态无法确认，本批未执行清理") from exc
    out["skipped_busy"] = sorted(busy)

    for d in sorted(PROJECTS_DIR.iterdir()):
        if not d.is_dir() or not (d / "state.db").exists() or d.name in busy:
            continue
        out["projects"] += 1
        try:
            d = project_dir(d.name)
            _inside(d, "source")
            if dry_run:
                out["source_freed"] += dir_size(d / "source")
                books = book_files(d)
                if books and drop_book:
                    if _ready_output(d) or _copies_present(d, books):
                        out["book_freed"] += sum(dir_size(b) for b in books)
                    elif drop_book:
                        out["book_kept"].append([d.name, _src_name(d) or "(无名字)"])
            else:
                r = clean_project(d.name, drop_book=drop_book)
                out["source_freed"] += r["source_freed"]
                out["book_freed"] += r["book_freed"]
                if "book.*" in r["kept"]:
                    out["book_kept"].append([d.name, _src_name(d) or "(无名字)"])
        except ProjectBusy:
            out["skipped_busy"].append(d.name)
        except ActivityUnknown:
            raise
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{d.name}: {type(e).__name__}: {e}")
    return out


# ---------------- 按需重建 source/ ----------------

def ensure_source(pid: str) -> bool:
    """只在整本解包成功后发布新目录，保留现存目录及独立数据。"""
    try:
        pdir = project_dir(pid)
        src = _inside(pdir, "source")
        if src.is_dir():
            return True
        books = book_files(pdir)
        if not books or src.exists():
            return False
        book = next((b for b in books if b.suffix.lower() == ".epub"), None)
        with tempfile.TemporaryDirectory(prefix=".source-stage-", dir=pdir) as tmp:
            stage = Path(tmp) / "source"
            stage.mkdir()
            if book is None:
                for name in ("images", "thumbs", "pages"):
                    (stage / name).mkdir()
            else:
                with zipfile.ZipFile(book) as zf:
                    count = 0
                    for info in zf.infolist():
                        name = info.filename
                        if not entry_name_ok(name):
                            return False
                        dest = _inside(stage, name[:-1] if info.is_dir() else name)
                        if info.is_dir():
                            dest.mkdir(parents=True, exist_ok=True)
                            continue
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info) as fin, dest.open("xb") as fout:
                            shutil.copyfileobj(fin, fout, 1 << 20)
                        count += 1
                    if not count:
                        return False
            if src.exists():
                return False
            stage.rename(src)
        return True
    except (zipfile.BadZipFile, ValueError, RuntimeError, OSError):
        return False


def ensure_embedded_images(pid: str, page_no: int = 0) -> int:
    """PDF：把 blocks 引用到、但磁盘上已缺的 `images/*` 重新提取出来。

    `page_no>0` 时只处理该页。返回补出来的文件数。文件名与导入时一致
    （`p{页号:04d}_i{序号}.{ext}`），所以能对上库里的 img_path。
    """
    pdir = project_dir(pid)
    state = _inside(pdir, "state.db")
    if not state.exists():
        return 0
    book = _inside(pdir, "book.pdf")
    if not book.exists():
        return 0
    try:
        conn = db.connect(state, db.READONLY)
        sql = ("SELECT DISTINCT img_path, page_no FROM blocks "
               "WHERE img_path LIKE 'images/%'")
        args: tuple = ()
        if page_no:
            sql += " AND page_no=?"
            args = (page_no,)
        rows = conn.execute(sql, args).fetchall()
        conn.close()
    except Exception:
        return 0
    src = pdir / "source"
    missing: dict[int, list[str]] = {}
    for r in rows:
        img = r["img_path"]
        if not image_path(pdir, img).exists():
            missing.setdefault(int(r["page_no"] or 0), []).append(img)
    if not missing:
        return 0
    try:
        import fitz
        from .importers.pdf_importer import _extract_images
    except Exception:
        return 0
    made = 0
    try:
        doc = fitz.open(str(book))
    except Exception:
        return 0
    try:
        for pno, paths in missing.items():
            # page_no=0 是历史数据里的特例（早期导入），按第 1 页处理
            idx = max(0, pno - 1)
            if idx >= doc.page_count:
                continue
            page = doc[idx]
            has_text = bool(page.get_text().strip())
            page_h = max(page.rect.height, 1)
            area = page.rect.width * (page_h if has_text else page.rect.height)
            _extract_images(page, set(), _inside(src, "images"), pno, area, has_text)
            for rel in paths:
                f = image_path(pdir, rel)
                if f.exists():
                    made += 1
                    continue
                # 导入时体积 >3MB 会被转成 JPEG，扩展名跟库里记的不一样：
                # 同名的其它扩展名就当成同一个素材接上
                same_stem = [a for a in f.parent.iterdir() if a.is_file() and a.stem == f.stem and a.resolve() == a]
                if same_stem:
                    try:
                        raw = image_path(pdir, same_stem[0].relative_to(src).as_posix()).read_bytes()
                        with f.open("xb") as dest:
                            dest.write(raw)
                        made += 1
                    except OSError:
                        pass
    finally:
        doc.close()
    return made


def ensure_one_image(pid: str, img_path: str, page_no: int) -> bytes | None:
    """单张素材兜底（给 OCR 用）：缺 `images/*` 就先补提，仍缺返回 None。"""
    pdir = project_dir(pid)
    try:
        f = image_path(pdir, img_path)
    except (ValueError, OSError):
        return None
    if f.is_file():
        try:
            return f.read_bytes()
        except OSError:
            return None
    if img_path.startswith("images/"):
        ensure_embedded_images(pid, page_no=page_no)
        if f.is_file():
            try:
                return image_path(pdir, img_path).read_bytes()
            except OSError:
                return None
    return None
