import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))

import pikpak_ai as ai

CFG = {"base_url": "https://example.invalid/v1/", "model": "test-model", "api_key": "sk-1234567890abcdef"}
CALLS = []


def reply(content):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def run(coro):
    return asyncio.run(coro)


class AITests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pikpak_ai_test_"))
        for obj, name in ((ai, "CONFIG_FILE"), (ai, "RESULTS_FILE"), (ai.pd, "DATA_DIR")):
            patcher = mock.patch.object(obj, name, self.tmp / (name.lower() + ".json" if name != "DATA_DIR" else "data"))
            patcher.start()
            self.addCleanup(patcher.stop)
        ai.pd.DATA_DIR.mkdir(exist_ok=True)
        real = httpx.AsyncClient
        CALLS.clear()

        def handler(request):
            CALLS.append(request)
            status = getattr(self, "status", None)
            if callable(status):
                return status(request)
            return status if status is not None else reply(json.dumps({"items": [
                {"i": 0, "ad": False, "clean": "标题.mp4", "reason": "去掉域名"},
                {"i": 1, "ad": True, "clean": "", "reason": "推广图片"},
                {"i": 7, "ad": True},
                {"x": 1},
            ]}))

        patcher = mock.patch.object(ai.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_config_masks_key_and_keeps_old_key_when_blank(self):
        ai.save_config("https://example.invalid/v1", "model-a", "sk-1234567890abcdef")
        pub = ai.public_config()
        self.assertEqual((pub["base_url"], pub["model"], pub["api_key_set"]), ("https://example.invalid/v1", "model-a", True))
        self.assertEqual(pub["api_key_masked"], "sk-****cdef")
        self.assertNotIn("1234567890abcdef", json.dumps(pub))
        ai.save_config("https://example.invalid/v2", "model-b", "")
        self.assertEqual(ai.load_config()["api_key"], "sk-1234567890abcdef")
        self.assertEqual(ai.public_config()["api_key_masked"], "sk-****cdef")
        ai.save_config("https://example.invalid/v2", "model-b", "sk-zzzzzzzzzzzzzzzz")
        self.assertEqual(ai.public_config()["api_key_masked"], "sk-****zzzz")

    def test_analyze_batch(self):
        items = [{"name": "2048.cc-标题.mp4", "kind": "file", "size": 10}, {"name": "推广图.gif", "kind": "file", "size": 5}]
        out = run(ai.analyze_batch(CFG, items))
        self.assertEqual(out[0]["clean"], "标题.mp4")
        self.assertTrue(out[1]["ad"])
        self.assertEqual(set(out), {0, 1})
        body = json.loads(CALLS[0].content)
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(json.loads(body["messages"][1]["content"])["items"][0]["name"], "2048.cc-标题.mp4")
        self.assertEqual(CALLS[0].headers["authorization"], "Bearer sk-1234567890abcdef")
        self.assertEqual(ai.result_key("file", "a", 1), ai.result_key("file", "a", 1))

    def test_parse_reply(self):
        fenced = "```json\n{\"items\":[{\"i\":0,\"ad\":true}]}\n```"
        self.assertEqual(ai.parse_reply(fenced), [{"i": 0, "ad": True}])
        self.assertEqual(ai.parse_reply('[{"i": 0}]'), [{"i": 0}])
        with self.assertRaises(ai.AIError):
            ai.parse_reply("抱歉，我无法处理")
        with self.assertRaises(ai.AIError):
            ai.parse_reply('{"result": []}')

    def test_sanitize_clean(self):
        self.assertEqual(ai.sanitize_clean("2048.cc-标题.mp4", "标题.mp4", False), "标题.mp4")
        self.assertEqual(ai.sanitize_clean("2048.cc-标题.mp4", "标题.mkv", False), "")
        self.assertEqual(ai.sanitize_clean("2048.cc-标题.mp4", "2048.cc-标题.mp4", False), "")
        self.assertEqual(ai.sanitize_clean("2048.cc-标题.mp4", "标题/附件.mp4", False), "")
        self.assertEqual(ai.sanitize_clean("2048.cc-标题.mp4", ".mp4", False), "")
        self.assertEqual(ai.sanitize_clean("2048.cc-目录", "目录", True), "目录")

    def test_errors_and_retries(self):
        self.status = lambda request: httpx.Response(401, text="bad key")
        with self.assertRaisesRegex(ai.AIError, "401"):
            run(ai.chat(CFG, [{"role": "user", "content": "hi"}]))
        self.assertEqual(len(CALLS), 1)
        self.status = None
        with self.assertRaisesRegex(ai.AIError, "尚未配置"):
            run(ai.chat({"base_url": "", "model": "", "api_key": ""}, [{"role": "user", "content": "hi"}]))
        self.assertEqual(len(CALLS), 1)
        seq = iter([httpx.Response(503, text="busy"), reply("第二次成功")])
        self.status = lambda request: next(seq)
        before = len(CALLS)
        with mock.patch.object(ai, "RETRY_WAIT", 0):
            content = run(ai.chat(CFG, [{"role": "user", "content": "hi"}]))
        self.assertEqual(content, "第二次成功")
        self.assertEqual(len(CALLS) - before, 2)

    def test_results_roundtrip(self):
        self.assertEqual(ai.load_results(), {})
        ai.save_results({"k": {"ad": True, "clean": "", "reason": "x", "model": "m", "time": "t"}})
        self.assertTrue(ai.load_results()["k"]["ad"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
