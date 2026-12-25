# -*- coding: utf-8 -*-
"""输出设置中的端口号（供 start.bat 读取）。"""
import json
import os

try:
    if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "settings.json")):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "settings.json"), encoding="utf-8") as f:
            print(json.load(f).get("port", 8765))
    else:
        print(8765)
except Exception:
    print(8765)
