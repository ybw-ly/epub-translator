# -*- coding: utf-8 -*-
"""验证 think 参数位置对 OCR 的影响：旧写法(options.think) vs 新写法(顶层 think)"""
import sys, os, time, base64, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import requests, warnings
warnings.filterwarnings("ignore")

from app.vision.prompts import build_ocr_prompt

IMG = sys.argv[1] if len(sys.argv) > 1 else \
    r"<WORKSPACE>\agentworkplace2\epub-translator\projects\275dac6d\source\pages\p0001.png"
with open(IMG, "rb") as f:
    b64 = base64.b64encode(f.read()).decode()
print("图片: %s  (%.2f MB base64)" % (os.path.basename(IMG), len(b64) / 1048576.0))
prompt = build_ocr_prompt()
print("prompt 前 80 字:", prompt[:80].replace("\n", " "))
print()

s = requests.Session()
s.trust_env = False

VARIANTS = {
    "旧写法 options.think=False": {
        "options": {"temperature": 0, "num_ctx": 8192, "think": False},
        "max_tokens": 2000,
    },
    "新写法 顶层 think=False + num_predict": {
        "think": False,
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 2000},
    },
}

# 跑两轮：第一轮含模型加载（冷），第二轮两者都是热态，对比才公平
results = {}
for rnd in (1, 2):
    for label, extra in VARIANTS.items():
        payload = {
            "model": "qwen3-vl:8b",
            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
            "stream": False,
            "keep_alive": "10m",
        }
        payload.update(extra)
        t0 = time.time()
        try:
            r = s.post("http://127.0.0.1:11434/api/chat", json=payload, timeout=600)
            dt = time.time() - t0
            if r.status_code != 200:
                print("[第%d轮 %s] HTTP %s (%.1fs) %s\n" % (rnd, label, r.status_code, dt, r.text[:150]))
                continue
            d = r.json()
            msg = d.get("message") or {}
            content = msg.get("content", "")
            thinking = msg.get("thinking", "") or ""
            print("[第%d轮 %s] %.1fs | 输出 %d 字 | thinking %d 字 | eval_count=%s"
                  % (rnd, label, dt, len(content), len(thinking), d.get("eval_count")))
            if rnd == 2:
                results[label] = dt
        except Exception as e:
            print("[第%d轮 %s] 异常 %.1fs: %s\n" % (rnd, label, time.time() - t0, str(e)[:150]))
print()
if len(results) == 2:
    a, b = results["旧写法 options.think=False"], results["新写法 顶层 think=False + num_predict"]
    print("== 热态对比 ==")
    print("  旧 %.1fs  →  新 %.1fs   提速 %.1f 倍" % (a, b, a / b if b else 0))
s.close()
