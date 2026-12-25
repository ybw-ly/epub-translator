# -*- coding: utf-8 -*-
"""Prompt 模板：双向翻译、术语表注入、批间上下文。"""
from __future__ import annotations

import json

LANG_NAMES = {
    "en": "English（英语）",
    "zh": "简体中文",
    "zh-CN": "简体中文",
    "ja": "日语",
    "de": "德语",
    "fr": "法语",
    "other": "原文语言",
}


def lang_name(code: str) -> str:
    return LANG_NAMES.get((code or "").split("-")[0], code or "原文语言")


SYSTEM_TMPL = """你是资深小说译者，将电子书内容从 {src} 翻译为 {tgt}。要求：
1. 只输出 JSON 对象，不要输出任何解释性文字。
2. 保持每段的换行结构（段落内 \\n 保持）。
3. 保留数字、编号、年份、`* * *` 等分隔符、引号风格。
4. 段落数量必须与输入完全一致，不得合并或拆分段。
5. 专有名词（人名/地名/组织名）必须使用术语表；术语表中未收录的，按全书统一原则音译。
6. 章节标题格式：Chapter 12 → 第十二章、Part One → 第一部、Prologue → 序章、Epilogue → 尾声、Interlude → 间章；若已是目标语言风格则原样保留。
7. 译文要流畅自然，符合 {tgt} 母语者的阅读习惯，但不得改变原文含义、语气与信息量。
8. 输入中的 {{IMG}} 是公式或插图的占位符：必须在译文对应位置**原样保留**，不得翻译、
   不得增删、不得改动花括号（输入有几个就必须输出几个），它两侧的语序按译文自然调整。"""

USER_TMPL = """术语表（原文 → 译文，必须遵守）：
{glossary}

前一段的参考译文（保持连贯性）：
{context}

待译段落（JSON 数组）：
{texts}

输出格式：{{"translations": ["第1段译文", "第2段译文", ...]}}，与输入段落一一对应。"""


def build_messages(
    src_lang: str,
    tgt_lang: str,
    texts: list[str],
    glossary: list[tuple[str, str]] | None = None,
    context: list[str] | None = None,
) -> list[dict]:
    """构建 chat messages。"""
    src = lang_name(src_lang)
    tgt = lang_name(tgt_lang)
    system = SYSTEM_TMPL.format(src=src, tgt=tgt)

    if glossary:
        gl_lines = "\n".join(f"{t} → {v}" for t, v in glossary[:200])
    else:
        gl_lines = "（无）"
    ctx = "\n".join(context[-2:]) if context else "（无）"
    user = USER_TMPL.format(glossary=gl_lines, context=ctx, texts=json.dumps(texts, ensure_ascii=False))
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
