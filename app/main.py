# -*- coding: utf-8 -*-
"""FastAPI 入口：静态托管 + 路由注册 + 启动清理孤儿 translating 块。"""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
from contextlib import asynccontextmanager, closing, contextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import PROJECTS_DIR, WEB_DIR
from .routers import blocks as blocks_router
from .routers import build as build_router
from .routers import cleanup as cleanup_router
from .routers import glossary as glossary_router
from .routers import nav as nav_router
from .routers import ocr as ocr_router
from .routers import projects as projects_router
from .routers import settings as settings_router
from .routers import translate as translate_router


@contextmanager
def _workspace_owner():
    """同一项目库只允许一个工作台进程执行后台恢复。退出或崩溃后由系统释锁。"""
    from .config import DATA_DIR
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with (DATA_DIR / ".workspace.lock").open("a+b") as fp:
        fp.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("无法独占译书工作区，请检查已有进程或目录权限") from exc
        yield


def cleanup_orphan_blocks(stop=None):
    """逐书恢复中断块。不能把当前任务正在翻译的块重新入队。"""
    from .config import PROJECTS_DIR
    from . import db
    from .tasks import manager
    if not PROJECTS_DIR.exists():
        return
    for d in PROJECTS_DIR.iterdir():
        if stop is not None and stop.is_set():
            break
        state = d / "state.db"
        if not state.is_file():
            continue
        with manager.recovery_slot(d.name) as acquired:
            if not acquired:
                continue
            try:
                with closing(db.connect(state)) as conn:
                    has_nav = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav'"
                    ).fetchone()
                    if not has_nav:
                        db.migrate_db(conn)
                        conn.commit()
                    if conn.execute(
                        "SELECT 1 FROM blocks WHERE status='translating' LIMIT 1"
                    ).fetchone():
                        conn.execute(
                            "UPDATE blocks SET status='pending', error='上次任务中断，已重置' "
                            "WHERE status='translating'"
                        )
                        conn.commit()
            except sqlite3.Error as exc:
                logging.getLogger(__name__).warning(
                    "单书启动恢复失败 (%s)，保留原状态", type(exc).__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from . import library as library_mod
    with _workspace_owner():
        stop = threading.Event()
        worker = threading.Thread(target=cleanup_orphan_blocks, args=(stop,), daemon=True)
        worker.start()
        try:
            threading.Thread(target=library_mod.refresh_background, daemon=True).start()
            yield
        finally:
            stop.set()
            await asyncio.to_thread(worker.join)


app = FastAPI(title="译书 EPUB 翻译工作台", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(projects_router.router)
app.include_router(projects_router.library_router)
app.include_router(blocks_router.router)
app.include_router(glossary_router.router)
app.include_router(translate_router.router)
app.include_router(ocr_router.router)
app.include_router(nav_router.router)
app.include_router(build_router.router)
app.include_router(cleanup_router.router)
app.include_router(settings_router.router)

if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
    # 目录制作软件（独立前端，与翻译工作台共用后端与项目数据）
    if (WEB_DIR / "nav-app").exists():
        app.mount("/nav-app", StaticFiles(directory=str(WEB_DIR / "nav-app"), html=True),
                  name="nav-app")
    if PROJECTS_DIR.exists():
        app.mount("/static/projects", StaticFiles(directory=str(PROJECTS_DIR)), name="projects-static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(str(WEB_DIR / "index.html"))


def run(port: int = 8765):
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    from .config import get_settings
    run(int(get_settings().get("port", 8765)))
