# -*- coding: utf-8 -*-
"""块路由：分页/筛选/编辑（乐观锁）/批量重翻/整章预览。"""
from __future__ import annotations

import zipfile

from fastapi import APIRouter, HTTPException

from .. import db, projects as svc
from ..epub.build import build_epub
from ..schemas import BlockPatch, RetranslateReq

router = APIRouter(prefix="/api/projects/{pid}", tags=["blocks"])

STATUS_MAP = {
    "pending": db.ST_PENDING,
    "translating": db.ST_TRANSLATING,
    "done": db.ST_DONE,
    "failed": db.ST_FAILED,
    "confirmed": db.ST_CONFIRMED,
    "ocr_done": "ocr_done",
}


def _conn(pid: str):
    pdir = svc.project_dir(pid)
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    return db.connect(pdir / "state.db")


@router.get("/blocks")
def list_blocks(pid: str, file_id: int = 0, status: str = "", kind: str = "",
                q: str = "", page: int = 1, size: int = 100):
    conn = _conn(pid)
    where, args = [], []
    if file_id:
        where.append("b.file_id=?")
        args.append(file_id)
    if status and status in STATUS_MAP:
        where.append("b.status=?")
        args.append(STATUS_MAP[status])
    if kind in ("elem", "mixed", "tn", "img"):
        where.append("b.kind=?")
        args.append(kind)
    if q:
        where.append("(b.text LIKE ? OR b.translation LIKE ?)")
        args += [f"%{q}%", f"%{q}%"]
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    page = max(1, page)
    size = min(max(1, size), 500)
    total = conn.execute(f"SELECT COUNT(*) c FROM blocks b {wsql}", args).fetchone()["c"]
    rows = conn.execute(
        f"SELECT b.id, b.file_id, f.path AS file_path, b.path AS el_path, b.kind, b.tag, "
        f"b.text, b.translation, b.status, b.error, b.version, b.seq, b.img_path "
        f"FROM blocks b JOIN files f ON f.id=b.file_id {wsql} "
        f"ORDER BY b.file_id, b.seq LIMIT ? OFFSET ?",
        args + [size, (page - 1) * size],
    ).fetchall()
    conn.close()
    return {
        "total": total,
        "page": page,
        "size": size,
        "blocks": [dict(r) for r in rows],
    }


@router.get("/blocks/locate")
def locate_block(pid: str, file_id: int, text: str, size: int = 100):
    """目录导航定位：按标题文本找块所在分页（多级容错匹配）。

    返回 {block_id, page}——前端加载该页即可看到并高亮目标块。
    匹配级：L1 归一化全等 → L2 双向包含（块文本与标题互为子串，限标题长度）
    → L3 目标的首个词（≥4 字符）匹配块开头。
    """
    conn = _conn(pid)
    rows = conn.execute(
        "SELECT id, seq, text FROM blocks WHERE file_id=? "
        "AND kind IN ('elem','mixed','img') ORDER BY seq",
        (file_id,),
    ).fetchall()
    conn.close()
    # 归一化：去空白 + 去分隔符（-·—.,:;' 等）+ 小写（OCR 多行文本也能匹配）
    _SEP = set("-·—–.,:;'\"’‘!?()[]{}")
    norm = lambda s: "".join(c for c in (s or "").lower()
                             if not c.isspace() and c not in _SEP)
    target = norm(text)
    if not target:
        return {"ok": False}

    def _try(fn):
        r = next((r for r in rows if fn(norm(r["text"]))), None)
        return r

    hit = _try(lambda b: b == target)
    if not hit:
        # L2：双向包含（限制标题长度 ≤60 与块文本长度，防命中整段正文）
        hit = _try(lambda b: 3 <= len(target) <= 60 and len(b) <= 60
                   and (target in b or b in target))
    if not hit:
        # L3：目标任一词（≥4 字符，按分隔符拆）匹配块开头
        #（如 "Chapter I - The Ambitious" → 块 "THE AMBITIOUS ONE" 命中 "ambitious"）
        words = [w for w in target.replace("-", " ").split() if len(w) >= 4]
        for w in sorted(set(words), key=len, reverse=True):
            hit = _try(lambda b, w=w: b.startswith(w))
            if hit:
                break
    if not hit:
        return {"ok": False}
    size = max(1, min(size, 500))
    return {"ok": True, "block_id": hit["id"], "page": hit["seq"] // size + 1}


@router.patch("/blocks/{bid}")
def patch_block(pid: str, bid: int, body: BlockPatch):
    conn = _conn(pid)
    row = conn.execute("SELECT * FROM blocks WHERE id=?", (bid,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(404, "块不存在")
    # 乐观锁：客户端携带 version，不一致说明已被任务/他人修改
    if body.version is not None and body.version != row["version"]:
        conn.close()
        raise HTTPException(409, "块已被修改，请刷新后重试")
    sets, args = [], []
    if body.translation is not None:
        sets.append("translation=?")
        args.append(body.translation)
    if body.status is not None:
        if body.status not in STATUS_MAP:
            conn.close()
            raise HTTPException(400, f"无效状态：{body.status}")
        sets.append("status=?")
        args.append(STATUS_MAP[body.status])
    if not sets:
        conn.close()
        return {"ok": True, "block": dict(row)}
    sets.append("version=version+1")
    sets.append("updated_at=datetime('now')")
    if body.status in ("done", "confirmed") or body.translation is not None and body.status is None:
        sets.append("error=NULL")
    args.append(bid)
    conn.execute(f"UPDATE blocks SET {', '.join(sets)} WHERE id=?", args)
    _refresh_file_done(conn, row["file_id"])
    conn.commit()
    conn.close()
    return {"ok": True}


@router.post("/blocks/retranslate")
def retranslate(pid: str, body: RetranslateReq):
    conn = _conn(pid)
    where, args = [], []
    if body.block_ids:
        placeholders = ",".join("?" * len(body.block_ids))
        where.append(f"id IN ({placeholders})")
        args += body.block_ids
    if body.file_id:
        where.append("file_id=?")
        args.append(body.file_id)
    if body.status and body.status in STATUS_MAP:
        where.append("status=?")
        args.append(STATUS_MAP[body.status])
    if not where:
        conn.close()
        raise HTTPException(400, "需要指定 block_ids / file_id / status 之一")
    conn.execute(
        f"UPDATE blocks SET status='pending', error=NULL WHERE {' AND '.join(where)}",
        args,
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@router.get("/files/{fid}/preview")
def preview_file(pid: str, fid: int):
    """整章预览：该文件合成后的 HTML（含译文）。按格式分发。"""
    pdir = svc.project_dir(pid)
    conn = _conn(pid)
    fmt = db.get_meta(conn, "fmt", "epub")
    frow = conn.execute("SELECT id, path FROM files WHERE id=?", (fid,)).fetchone()
    if not frow:
        conn.close()
        raise HTTPException(404, "文件不存在")

    if fmt == "pdf":
        # PDF：从 blocks 生成预览页（与合成一致，含 pos_y 排版）
        from ..builders.epub_from_dir import _page_xhtml
        page_no = conn.execute("SELECT COUNT(*) c FROM files WHERE kind='xhtml' AND id<=?", (fid,)).fetchone()["c"]
        blocks = conn.execute(
            "SELECT path, kind, text, translation, img_path, pos_y FROM blocks "
            "WHERE file_id=? ORDER BY seq",
            (fid,),
        ).fetchall()
        conn.close()
        bdicts = []
        for b in blocks:
            d = dict(b)
            if d["kind"] == "img":
                d["pos_y"] = d.get("pos_y") or 0
            bdicts.append(d)
        html = _page_xhtml(page_no, bdicts)
        return {"path": frow["path"], "html": html}

    # epub/azw3：从 book.epub 重建
    blocks = conn.execute(
        "SELECT path, kind, text, translation FROM blocks WHERE file_id=? "
        "AND translation IS NOT NULL AND translation != '' "
        "AND status IN ('done','confirmed') ORDER BY seq",
        (fid,),
    ).fetchall()
    conn.close()
    from ..epub.extract import rebuild_xhtml
    with zipfile.ZipFile(pdir / "book.epub") as zf:
        raw = zf.read(frow["path"])
    rebuilt = rebuild_xhtml(raw, [dict(b) for b in blocks])
    html = rebuilt.decode("utf-8", "replace") if rebuilt else raw.decode("utf-8", "replace")
    return {"path": frow["path"], "html": html}


def _refresh_file_done(conn, file_id: int):
    conn.execute(
        "UPDATE files SET done_count = (SELECT COUNT(*) FROM blocks "
        "WHERE file_id=? AND status IN ('done','confirmed')) WHERE id=?",
        (file_id, file_id),
    )
