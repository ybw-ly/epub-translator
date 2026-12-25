# -*- coding: utf-8 -*-
"""全局配置：路径常量 + data/settings.json 读写 + DeepSeek API key 来源。"""
import json
import os
import re
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
PROJECTS_DIR = BASE_DIR / "projects"
WEB_DIR = BASE_DIR / "web"
SETTINGS_FILE = DATA_DIR / "settings.json"

DSH_CREDENTIALS = Path.home() / ".dsh" / ".credentials.yaml"
DEEPSEEK_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"

# 预估单价（元 / 百万 token），仅用于 UI 费用估算
DEFAULT_PRICES = {"input": 2.0, "output": 8.0}  # deepseek-chat 2026 参考价，可在设置中改

DEFAULT_SETTINGS = {
    "provider": "google",       # 翻译引擎：google（默认）| deepseek | lumina（本地 OpenAI 兼容）
    "api_key": "",
    "api_base": DEEPSEEK_BASE,
    "model": DEFAULT_MODEL,
    "google_api_key": "",       # Google Cloud Translation API key（v2，官方接口）
    "google_proxy": "",         # 留空 = 走系统代理；或填 http://127.0.0.1:7890 等
    "concurrency": 8,       # 在飞批次上限
    "batch_size": 4,        # 每批段落数 1-16
    "timeout": 120,         # 单请求超时秒
    "temperature": 1.3,
    "max_tokens": 4096,
    "library_dir": "<DRIVE>\\02-Books\\电子书",
    "library_dirs": ["<DRIVE>\\02-Books\\电子书", "<DRIVE>\\看书"],   # 书库多目录（v2.2+）
    "default_target": "zh-CN",  # 默认目标语言；导入时按书语言自动判定
    "output_suffix": "（译文）",
    "price_input": DEFAULT_PRICES["input"],
    "price_output": DEFAULT_PRICES["output"],
    "port": 8765,
    # v2：本地图像识别（Ollama）
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_model": "qwen3-vl:8b",
    "ocr_dpi": 200,
    "ocr_timeout": 600,
    # v2.2+：AI 目录生成（navgen）
    "nav_provider": "deepseek",   # deepseek API（快）| ollama（本地免费）
    "nav_batch": 100,             # 每批候选数（API 快可加大；ollama 建议 40）
    # v2.3：缓存策略 —— source/（解包副本）与 book.*（源书副本）只属于"翻译进行中"，
    # 合成成功后自动清掉；译文 state.db 与成品 output/ 永远保留（见 app/cleanup.py）
    "cleanup_after_build": True,  # 合成成功后自动清该项目
    "cleanup_drop_book": True,    # 连源书副本一起清（原件不在书库且无成品时会自动保留）
}

_lock = threading.Lock()
_cached = None


def ensure_dirs():
    for d in (DATA_DIR, PROJECTS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def _read_file() -> dict:
    global _cached
    ensure_dirs()
    if not SETTINGS_FILE.exists():
        return {}
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_file(data: dict):
    ensure_dirs()
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(SETTINGS_FILE)


def get_settings() -> dict:
    global _cached
    with _lock:
        if _cached is None:
            merged = dict(DEFAULT_SETTINGS)
            merged.update({k: v for k, v in _read_file().items() if v is not None})
            _cached = merged
        return dict(_cached)


def update_settings(patch: dict) -> dict:
    global _cached
    with _lock:
        data = dict(DEFAULT_SETTINGS)
        data.update(_read_file())
        for k, v in patch.items():
            if v is None:
                continue
            if k in ("api_key", "google_api_key") and isinstance(v, str) and v.startswith("***"):
                continue  # 掩码值不改写
            data[k] = v
        _write_file(data)
        _cached = data
        return dict(data)


def get_api_key() -> str:
    """API key 优先级：settings.json > dsh .credentials.yaml > ''。"""
    s = get_settings()
    if s.get("api_key"):
        return s["api_key"].strip()
    return load_dsh_api_key()


def load_dsh_api_key() -> str:
    """从 dsh 凭据文件读取 DEEPSEEK_API_KEY，yaml 解析 + 正则兜底。"""
    try:
        import yaml
        with open(DSH_CREDENTIALS, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if isinstance(data, dict) and data.get("DEEPSEEK_API_KEY"):
            return str(data["DEEPSEEK_API_KEY"]).strip()
    except Exception:
        pass
    try:
        text = DSH_CREDENTIALS.read_text(encoding="utf-8")
        m = re.search(r'^\s*DEEPSEEK_API_KEY\s*:\s*["\']?([^"\'\s]+)', text, re.M)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def mask_key(key: str) -> str:
    if len(key) <= 8:
        return "***"
    return key[:4] + "***" + key[-4:]


def key_source() -> str:
    """当前 key 来自哪里，供 UI 提示。"""
    s = get_settings()
    if s.get("api_key"):
        return "settings"
    if load_dsh_api_key():
        return "dsh"
    return "none"
