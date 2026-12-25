# -*- coding: utf-8 -*-
"""pydantic 请求/响应模型。"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
    src_path: Optional[str] = None          # 书库文件路径
    tgt_lang: Optional[str] = None          # 覆盖目标语言


class BlockPatch(BaseModel):
    translation: Optional[str] = None
    status: Optional[str] = None            # done | confirmed | pending(重翻)
    version: Optional[int] = None           # 乐观锁


class RetranslateReq(BaseModel):
    block_ids: Optional[list[int]] = None
    file_id: Optional[int] = None
    status: Optional[str] = None            # failed 等


class TranslateStart(BaseModel):
    concurrency: Optional[int] = Field(None, ge=1, le=32)
    batch_size: Optional[int] = Field(None, ge=1, le=16)


class GlossaryItem(BaseModel):
    term: str
    trans: str
    direction: str = "both"
    note: Optional[str] = None


class BuildReq(BaseModel):
    target_lang: Optional[str] = None       # 覆盖合成语言
