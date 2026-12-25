# -*- coding: utf-8 -*-
"""生成桌面快捷方式（两个软件）：
- 译书.lnk        → start.bat      （翻译工作台，蓝底「译」）
- 译书-目录.lnk   → start-nav.bat  （目录制作，绿底「目」）

可重复运行（幂等，覆盖旧快捷方式）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE_DIR = Path(__file__).resolve().parent
ICO_TRANS = BASE_DIR / "译书.ico"
ICO_NAV = BASE_DIR / "译书-目录.ico"


def _find_font():
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
              "C:/Windows/Fonts/simsun.ttc"):
        if os.path.exists(p):
            return p
    return None


def make_icon(path: Path, bg: tuple, text: str, sub: str) -> Path:
    """PIL 生成 256px 圆角底 + 主字/副字图标。"""
    from PIL import Image, ImageDraw, ImageFont

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    radius = 48
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=bg)
    for i in range(size // 2):
        alpha = int(30 * (i / (size / 2)))
        dark = tuple(max(c - 40, 0) for c in bg[:3])
        d.rounded_rectangle([0, size // 2 + i, size - 1, size - 1], radius=radius,
                            fill=dark + (alpha,))
    font_path = _find_font()
    font = ImageFont.truetype(font_path, 150) if font_path else ImageFont.load_default()
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    d.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1] - 4), text,
           font=font, fill=(255, 255, 255, 255))
    small_font = ImageFont.truetype(font_path, 56) if font_path else ImageFont.load_default()
    bbox2 = d.textbbox((0, 0), sub, font=small_font)
    d.text((size - 78 - bbox2[0], size - 74 - bbox2[1]), sub,
           font=small_font, fill=(230, 240, 255, 220))
    img.save(path, format="ICO", sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])
    return path


def _ps_shortcut(name: str, target: str, icon: Path, desc: str):
    ps = f"""
$desktop = [Environment]::GetFolderPath('Desktop')
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut((Join-Path $desktop '{name}.lnk'))
$sc.TargetPath = '{target}'
$sc.WorkingDirectory = '{BASE_DIR}'
$sc.IconLocation = '{icon},0'
$sc.Description = '{desc}'
$sc.Save()
Write-Output $sc.FullName
"""
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"创建失败：{r.stderr or r.stdout}")
        sys.exit(1)
    print(f"快捷方式已创建：{r.stdout.strip()}")


if __name__ == "__main__":
    make_icon(ICO_TRANS, (79, 140, 255), "译", "书")
    make_icon(ICO_NAV, (47, 158, 68), "目", "录")
    print(f"图标：{ICO_TRANS} / {ICO_NAV}")
    _ps_shortcut("译书", str(BASE_DIR / "start.bat"), ICO_TRANS,
                 "译书 · EPUB/PDF/azw3 翻译工作台")
    _ps_shortcut("译书-目录", str(BASE_DIR / "start-nav.bat"), ICO_NAV,
                 "译书 · 目录制作：本地 AI 生成书籍导航目录")
