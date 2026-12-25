# -*- coding: utf-8 -*-
"""AI 目录生成（navgen）测试：候选启发式 / JSON 解析 / 判定 / 全流程入库。"""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.navgen import (JUDGE_PROMPT, _candidate_ok, _parse_json,
                        ai_judge, collect_candidates, generate_nav)


class TestCandidate(unittest.TestCase):
    def test_ok_pattern(self):
        self.assertTrue(_candidate_ok("Chapter 12: The Storm"))
        self.assertTrue(_candidate_ok("CHAPTER ONE"))
        self.assertTrue(_candidate_ok("第12章 风暴之眼"))
        self.assertTrue(_candidate_ok("PROLOGUE"))
        self.assertTrue(_candidate_ok("尾声"))

    def test_ok_uppercase(self):
        self.assertTrue(_candidate_ok("THE AMBITIOUS ONE"))
        self.assertTrue(_candidate_ok("DUTY BOUND"))

    def test_ok_chinese_short(self):
        self.assertTrue(_candidate_ok("分崩离析"))
        self.assertTrue(_candidate_ok("祸患根除"))

    def test_reject_body(self):
        self.assertFalse(_candidate_ok(
            "This is a long paragraph of ordinary body text."))      # 超长
        self.assertFalse(_candidate_ok("他说：“我们走吧。”"))          # 对话（弯引号）
        self.assertFalse(_candidate_ok("他说：\"我们走吧。\""))         # 对话（直引号）
        self.assertFalse(_candidate_ok("他转身走进房间，掩上了门。"))    # 句号结尾
        self.assertFalse(_candidate_ok("正文段落一，内容很长需要过滤掉"))  # 含逗号正文句
        self.assertFalse(_candidate_ok("12345"))                      # 页码
        self.assertFalse(_candidate_ok("ISBN 978-0-7869-5408-7"))     # ISBN
        self.assertFalse(_candidate_ok("http://example.com"))         # URL
        self.assertFalse(_candidate_ok(""))                            # 空

    def test_reject_lexicon(self):
        """词汇表条目排除（含全角字母变体 n．）。"""
        self.assertFalse(_candidate_ok("zero　n.　零"))
        self.assertFalse(_candidate_ok("ｚｅｒｏ　　　　　　ｎ．零"))     # 全角
        self.assertFalse(_candidate_ok("kevlar　n．　凯夫拉纤维"))

    def test_ok_fullwidth_uppercase(self):
        """全角大写标题 → 半角归一后识别。"""
        self.assertTrue(_candidate_ok("ＴＨＥ ＡＭＢＩＴＩＯＵＳ ＯＮＥ"))

    def test_reject_too_long(self):
        self.assertFalse(_candidate_ok("x" * 41))


class TestParseJson(unittest.TestCase):
    def test_clean(self):
        r = _parse_json('{"headings":[{"i":0,"level":2,"title":"T"}]}')
        self.assertEqual(r["headings"][0]["title"], "T")

    def test_markdown_fence(self):
        r = _parse_json('```json\n{"headings":[]}\n```')
        self.assertEqual(r["headings"], [])

    def test_noise_around(self):
        r = _parse_json('好的，这是结果：\n{"headings":[{"i":1,"level":1,"title":"A"}]}\n完毕')
        self.assertEqual(r["headings"][0]["i"], 1)

    def test_invalid(self):
        self.assertIsNone(_parse_json("无法解析的输出"))
        self.assertIsNone(_parse_json(""))


class TestAiJudge(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()

    def test_valid_output(self):
        self.client.chat_text = AsyncMock(return_value=(
            '{"headings":[{"i":10,"level":2,"title":"第一章 风暴"},'
            '{"i":11,"level":3,"title":"风眼"}]}'))
        batch = [{"id": i, "text": f"t{i}"} for i in range(5)]
        out = asyncio.run(ai_judge(self.client, batch, 10))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["i"], 10)
        self.assertEqual(out[0]["level"], 2)
        self.assertEqual(out[1]["title"], "风眼")

    def test_bad_output_raises(self):
        self.client.chat_text = AsyncMock(return_value="不是 JSON")
        batch = [{"id": 0, "text": "t"}]
        with self.assertRaises(RuntimeError):
            asyncio.run(ai_judge(self.client, batch, 0))

    def test_index_out_of_batch_dropped(self):
        self.client.chat_text = AsyncMock(return_value='{"headings":[{"i":99,"level":2,"title":"X"}]}')
        out = asyncio.run(ai_judge(self.client, [{"id": 0, "text": "t"}], 0))
        self.assertEqual(out, [])

    def test_index_as_string_or_float(self):
        """AI 输出编号可能是字符串/浮点数（"i": "10" 或 10.0）→ 容错转换。"""
        self.client.chat_text = AsyncMock(return_value=(
            '{"headings":[{"i":"10","level":2,"title":"S1"},'
            '{"i":11.0,"level":3,"title":"S2"}]}'))
        batch = [{"id": i, "text": f"t{i}"} for i in range(3)]
        out = asyncio.run(ai_judge(self.client, batch, 10))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["i"], 10)
        self.assertEqual(out[1]["i"], 11)


class TestGenerateNav(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pdir = Path(self.tmp.name)
        db.init_db(self.pdir / "state.db")
        conn = db.connect(self.pdir / "state.db")
        for i in range(2):
            cur = conn.execute("INSERT INTO files(path,kind,status) VALUES(?,?,'ok')",
                               (f"text/c{i}.xhtml", "xhtml"))
            fid = cur.lastrowid
            texts = ["CHAPTER ONE: The Storm", "正文段落一，内容很长需要过滤掉",
                     "他说：“晚上好。”", "THE AMBITIOUS ONE", "第2章 归来", "普通短句"]
            for j, t in enumerate(texts):
                conn.execute("INSERT INTO blocks(file_id,path,kind,text,seq) VALUES(?,?,?,?,?)",
                             (fid, f"p{j}", "elem", t, j))
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_collect_candidates(self):
        conn = db.connect(self.pdir / "state.db", db.READONLY)
        cands = collect_candidates(conn)
        conn.close()
        texts = [c["text"] for c in cands]
        self.assertIn("CHAPTER ONE: The Storm", texts)
        self.assertIn("THE AMBITIOUS ONE", texts)
        self.assertIn("第2章 归来", texts)
        self.assertNotIn("正文段落一，内容很长需要过滤掉", texts)
        self.assertNotIn("他说：“晚上好。”", texts)
        # 无句读中文短句是候选（交由 AI 判定过滤）——全项目限量 800
        self.assertLessEqual(len(cands), 800)

    def test_generate_e2e(self):
        """端到端：临时 PROJECTS_DIR 下建 pid 目录 → 全流程 → nav 表校验。"""
        import shutil
        pid = "testnav"
        proj_root = Path(self.tmp.name) / "projroot"
        (proj_root / pid).mkdir(parents=True)
        shutil.copyfile(self.pdir / "state.db", proj_root / pid / "state.db")

        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            async def close(self):
                pass
            async def chat_text(self, messages, max_tokens=2000):
                import json as _json
                prompt = messages[0]["content"]
                items = _json.loads(prompt[prompt.rindex("["):])
                hs = []
                for it in items:
                    if "CHAPTER" in it["text"] or "THE AMBITIOUS" in it["text"]:
                        hs.append({"i": it["i"], "level": 2, "title": it["text"]})
                return _json.dumps({"headings": hs})

        with patch("app.navgen.PROJECTS_DIR", proj_root), \
             patch("app.vision.client.OllamaClient", FakeClient), \
             patch("app.config.get_settings",
                   return_value={"nav_provider": "ollama", "nav_batch": 40}):
            res = asyncio.run(generate_nav(pid, asyncio.Event()))

        self.assertEqual(res["stopped"], "completed")
        # 2 个文件 × 2 个标题（CHAPTER ONE / THE AMBITIOUS ONE）
        self.assertEqual(res["n_headings"], 4)
        conn = db.connect(proj_root / pid / "state.db", db.READONLY)
        rows = conn.execute("SELECT id,parent_id,level,title,file_id,block_id,source FROM nav ORDER BY id").fetchall()
        conn.close()
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["title"], "CHAPTER ONE: The Storm")
        self.assertEqual(rows[0]["level"], 2)
        self.assertEqual(rows[0]["parent_id"], 0)
        self.assertEqual(rows[0]["source"], "ai")
        self.assertTrue(rows[0]["file_id"] > 0)
        self.assertTrue(rows[0]["block_id"] > 0)
        # 树：平级 level2 全部挂在根
        self.assertTrue(all(r["parent_id"] == 0 for r in rows))


if __name__ == "__main__":
    unittest.main()
