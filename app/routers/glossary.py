# -*- coding: utf-8 -*-
"""术语表路由：CRUD + CSV 导入导出。"""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, HTTPException, Response

from .. import db, projects as svc
from ..schemas import GlossaryItem

router = APIRouter(prefix="/api/projects/{pid}/glossary", tags=["glossary"])


def _conn(pid: str):
    if not svc.project_exists(pid):
        raise HTTPException(404, f"项目不存在：{pid}")
    return db.connect(svc.project_dir(pid) / "state.db")


@router.get("")
def list_glossary(pid: str, q: str = "", page: int = 1, size: int = 200):
    conn = _conn(pid)
    where, args = "", []
    if q:
        where = "WHERE term LIKE ? OR trans LIKE ? OR note LIKE ?"
        args = [f"%{q}%"] * 3
    total = conn.execute(f"SELECT COUNT(*) c FROM glossary {where}", args).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM glossary {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        args + [size, (page - 1) * size],
    ).fetchall()
    conn.close()
    return {"total": total, "items": [dict(r) for r in rows]}


@router.post("")
def add_glossary(pid: str, body: GlossaryItem):
    if not body.term.strip() or not body.trans.strip():
        raise HTTPException(400, "term 与 trans 不能为空")
    conn = _conn(pid)
    cur = conn.execute(
        "INSERT INTO glossary(term,trans,direction,note,created_at) VALUES(?,?,?,?,datetime('now'))",
        (body.term.strip(), body.trans.strip(), body.direction or "both", body.note),
    )
    conn.commit()
    gid = cur.lastrowid
    conn.close()
    return {"ok": True, "id": gid}


@router.patch("/{gid}")
def patch_glossary(pid: str, gid: int, body: GlossaryItem):
    conn = _conn(pid)
    cur = conn.execute(
        "UPDATE glossary SET term=?, trans=?, direction=?, note=? WHERE id=?",
        (body.term.strip(), body.trans.strip(), body.direction or "both", body.note, gid),
    )
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(404, "术语不存在")
    return {"ok": True}


@router.delete("/{gid}")
def delete_glossary(pid: str, gid: int):
    conn = _conn(pid)
    conn.execute("DELETE FROM glossary WHERE id=?", (gid,))
    conn.commit()
    conn.close()
    return {"ok": True}


@router.post("/import")
async def import_csv(pid: str, file: bytes = None):
    """CSV 格式：term,trans,direction,note（direction 可省略）。"""
    if not file:
        raise HTTPException(400, "缺少文件")
    try:
        text = file.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = file.decode("gb18030", errors="replace")
    conn = _conn(pid)
    n = 0
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2 or not row[0].strip():
            continue
        term, trans = row[0].strip(), row[1].strip()
        direction = row[2].strip() if len(row) > 2 and row[2].strip() else "both"
        note = row[3].strip() if len(row) > 3 else ""
        conn.execute(
            "INSERT INTO glossary(term,trans,direction,note,created_at) VALUES(?,?,?,?,datetime('now'))",
            (term, trans, direction, note),
        )
        n += 1
    conn.commit()
    conn.close()
    return {"ok": True, "imported": n}


@router.get("/export")
def export_csv(pid: str):
    conn = _conn(pid)
    rows = conn.execute("SELECT term,trans,direction,note FROM glossary ORDER BY id").fetchall()
    conn.close()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["term", "trans", "direction", "note"])
    for r in rows:
        w.writerow([r["term"], r["trans"], r["direction"], r["note"] or ""])
    data = "﻿" + buf.getvalue()  # BOM 便于 Excel 打开
    return Response(content=data.encode("utf-8"), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="glossary-{pid}.csv"'})
