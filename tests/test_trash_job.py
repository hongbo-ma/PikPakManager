import asyncio
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))

import pikpak_ads as ads
import pikpak_ai
import pikpak_dedup as pd
import pikpak_index as pi
import pikpak_ui as ui
from pikpakapi import PikpakException


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")


def ext_of(name):
    return name.rsplit(".", 1)[-1] if "." in name else ""


class FakeClient:
    def __init__(self, live, delay=0.01, fail_batch=False, auth_error=False, rename_mode="as_is"):
        self.live = live
        self.delay = delay
        self.fail_batch = fail_batch
        self.auth_error = auth_error
        self.rename_mode = rename_mode
        self.trashed = []
        self.calls = []
        self.renames = []

    async def offline_file_info(self, fid):
        await asyncio.sleep(self.delay)
        if self.auth_error:
            raise PikpakException("access token has expired")
        self.calls.append(("info", fid))
        if fid not in self.live:
            raise PikpakException("File or folder is not found")
        return dict(self.live[fid], id=fid, trashed=fid in self.trashed)

    async def delete_to_trash(self, ids):
        await asyncio.sleep(self.delay)
        self.calls.append(("trash", tuple(ids)))
        if self.fail_batch and len(ids) > 1:
            raise PikpakException("batch rejected")
        self.trashed.extend(ids)

    async def file_rename(self, fid, name):
        await asyncio.sleep(self.delay)
        self.renames.append((fid, name))
        if fid not in self.live:
            raise PikpakException("File or folder is not found")
        old = self.live[fid]["name"]
        if self.rename_mode == "dedupe" and ext_of(old):
            name = f"{name}.{ext_of(old)}"
        elif self.rename_mode == "append" and ext_of(old) and ext_of(name) != ext_of(old):
            name = f"{name}.{ext_of(old)}"
        self.live[fid]["name"] = name
        return {"id": fid, "name": name}


class JobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pikpak_job_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        data = self.tmp / "data"
        data.mkdir()
        for name in ("TRASHED_FILE", "TRASHED_FOLDERS_FILE", "TOKEN_FILE", "RESTORED_FILE", "PLAN_FILE", "CSV_FILE", "RENAMED_FILE"):
            self.patch(pd, name, data / (name.lower() + ".jsonl"))
        self.patch(pd, "DATA_DIR", data)
        self.patch(pi, "DATA_DIR", data)
        self.patch(pi, "FOLDERS_FILE", data / "folders.jsonl")
        self.patch(pi, "TRASHED_FILE", pd.TRASHED_FILE)
        self.patch(pi, "TRASHED_FOLDERS_FILE", pd.TRASHED_FOLDERS_FILE)
        self.patch(pi, "RENAMED_FILE", pd.RENAMED_FILE)
        self.patch(pikpak_ai, "CONFIG_FILE", data / "ai_config.json")
        self.patch(pikpak_ai, "RESULTS_FILE", data / "ai_results.json")
        self.patch(pd, "get_client", self.get_client)
        self.patch(ui, "READONLY", False)
        pd.TOKEN_FILE.write_text("{}", encoding="utf-8")
        write_jsonl(pi.FOLDERS_FILE, [{"id": "A", "name": "A", "parent_id": ""}, {"id": "B", "name": "2048.cc-B", "parent_id": "A"}, {"id": "C", "name": "C", "parent_id": ""}, {"id": "D", "name": "D", "parent_id": ""}, {"id": "E", "name": "E", "parent_id": ""}])
        write_jsonl(
            data / "files.jsonl",
            [
                {"id": "a1", "name": "2048.cc-a1.mp4", "parent_id": "A", "kind": "drive#file", "size": 100, "hash": "h1", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "a2", "name": "a2.mp4", "parent_id": "A", "kind": "drive#file", "size": 200, "hash": "h2", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "b1", "name": "b1.mp4", "parent_id": "B", "kind": "drive#file", "size": 50, "hash": "h3", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "c1", "name": "c1.mp4", "parent_id": "C", "kind": "drive#file", "size": 1000, "hash": "h4", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "f1", "name": "kcf9.com-f1.mp4", "parent_id": "", "kind": "drive#file", "size": 10, "hash": "h5", "created_time": "2024-02-03T00:00:00+08:00"},
                {"id": "f2", "name": "f2.mp4", "parent_id": "", "kind": "drive#file", "size": 20, "hash": "h6", "created_time": "2024-02-03T00:00:00+08:00"},
                {"id": "f3", "name": "f3.mp4", "parent_id": "C", "kind": "drive#file", "size": 30, "hash": "h7", "created_time": "2024-02-03T00:00:00+08:00"},
                {"id": "f4", "name": "f4.mp4", "parent_id": "", "kind": "drive#file", "size": 40, "hash": "h8", "created_time": "2024-02-03T00:00:00+08:00"},
                {"id": "ad1", "name": "2048社区扫码获取地址.png", "parent_id": "", "kind": "drive#file", "size": 5, "hash": "h9", "created_time": "2024-02-03T00:00:00+08:00"},
            ],
        )
        self.live = {
            "A": {"name": "A", "parent_id": "", "kind": "drive#folder"},
            "B": {"name": "2048.cc-B", "parent_id": "A", "kind": "drive#folder"},
            "C": {"name": "C", "parent_id": "", "kind": "drive#folder"},
            "E": {"name": "renamed", "parent_id": "", "kind": "drive#folder"},
            "a1": {"name": "2048.cc-a1.mp4", "parent_id": "A", "kind": "drive#file"},
            "f1": {"name": "kcf9.com-f1.mp4", "parent_id": "", "kind": "drive#file"},
            "f2": {"name": "f2.mp4", "parent_id": "", "kind": "drive#file"},
            "f3": {"name": "f3.mp4", "parent_id": "C", "kind": "drive#file"},
            "ad1": {"name": "2048社区扫码获取地址.png", "parent_id": "", "kind": "drive#file"},
        }
        self.client = FakeClient(self.live)
        self.app = ui.App()

    def patch(self, obj, name, value):
        patcher = mock.patch.object(obj, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def get_client(self):
        return self.client

    def wait_done(self, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = self.app.snapshot()
            if snap and snap["state"] == "done":
                return snap
            time.sleep(0.02)
        self.fail("任务超时未完成（疑似死锁）")

    def test_trash_folder_job(self):
        before = self.app.index.size[""]
        self.assertIsNotNone(self.app.start_trash("folder", ["A", "B", "C", "D", "E", "nope"]))
        snap = self.wait_done()
        self.assertEqual((snap["type"], snap["total"], snap["ok"], snap["skipped"]), ("trash", 5, 3, 2))
        self.assertEqual(snap["error"], "")
        self.assertEqual(sorted(self.client.trashed), ["A", "B", "C"])
        self.assertEqual(set(self.app.index.folders), {"E"})
        self.assertEqual(self.app.index.size[""], before - 350 - 1030)
        self.assertEqual([json.loads(l)["id"] for l in pd.TRASHED_FOLDERS_FILE.read_text(encoding="utf-8").splitlines()], ["A", "B", "C"])
        self.assertTrue(pd.TOKEN_FILE.exists())

    def test_trash_file_job(self):
        before = self.app.index.size[""]
        self.app.start_trash("file", ["f1", "f2", "f3", "f4"])
        snap = self.wait_done()
        self.assertEqual((snap["ok"], snap["skipped"]), (3, 1))
        self.assertEqual(sorted(self.client.trashed), ["f1", "f2", "f3"])
        self.assertEqual(set(self.app.index.file_by_id), {"a1", "a2", "b1", "c1", "ad1"})
        self.assertEqual(self.app.index.size[""], before - 100)
        self.assertEqual([x["id"] for x in self.app.nav("")["files"]], ["ad1"])
        self.assertEqual(len(pd.TRASHED_FILE.read_text(encoding="utf-8").splitlines()), 3)

    def test_batch_failure_falls_back_to_single(self):
        self.client = FakeClient(self.live, fail_batch=True)
        self.app.start_trash("file", ["f1", "f2"])
        snap = self.wait_done()
        self.assertEqual((snap["ok"], snap["skipped"]), (2, 0))
        self.assertIn(("trash", ("f1", "f2")), self.client.calls)
        self.assertIn(("trash", ("f1",)), self.client.calls)
        self.assertIn(("trash", ("f2",)), self.client.calls)

    def test_auth_failure_ends_job_and_keeps_loop_alive(self):
        self.client = FakeClient(self.live, auth_error=True)
        self.app.start_trash("file", ["f1"])
        snap = self.wait_done()
        self.assertIn("鉴权失败", snap["error"])
        self.assertEqual(snap["ok"], 0)
        self.assertFalse(pd.TOKEN_FILE.exists())
        self.assertIn("f1", self.app.index.file_by_id)
        self.client = FakeClient(self.live)
        self.app.start_trash("file", ["f1"])
        self.assertEqual(self.wait_done()["ok"], 1)

    def test_second_job_rejected_while_running(self):
        self.client = FakeClient(self.live, delay=0.3)
        self.assertIsNotNone(self.app.start_trash("file", ["f1", "f2"]))
        self.assertIsNone(self.app.start_trash("file", ["f3"]))
        self.assertEqual(self.wait_done()["ok"], 2)
        self.assertIsNotNone(self.app.start_trash("file", ["f3"]))
        self.assertEqual(self.wait_done()["ok"], 1)

    def test_rename_files(self):
        for mode in ("as_is", "append", "dedupe"):
            with self.subTest(mode=mode):
                self.client = FakeClient(self.live, rename_mode=mode)
                self.client.renames.clear()
                self.app.rename_mode = None
                self.app.client = None
                self.live["f1"]["name"] = self.app.index.file_by_id["f1"]["name"] = "kcf9.com-f1.mp4"
                self.live["f2"]["name"] = self.app.index.file_by_id["f2"]["name"] = "f2.mp4"
                self.app.start_rename([{"id": "f1", "kind": "file", "name": "f1.mp4"}, {"id": "f2", "kind": "file", "name": "f2-new.mp4"}])
                snap = self.wait_done()
                self.assertEqual((snap["type"], snap["ok"], snap["skipped"]), ("rename", 2, 0), snap)
                self.assertEqual([self.live[i]["name"] for i in ("f1", "f2")], ["f1.mp4", "f2-new.mp4"])
                self.assertEqual([self.app.index.file_by_id[i]["name"] for i in ("f1", "f2")], ["f1.mp4", "f2-new.mp4"])
                self.assertEqual(self.app.rename_mode, "stem" if mode == "dedupe" else "full")
                first = [n for fid, n in self.client.renames if fid == "f1"]
                self.assertEqual(first, ["f1.mp4", "f1"] if mode == "dedupe" else ["f1.mp4"], first)
        self.assertEqual([json.loads(l)["new"] for l in pd.RENAMED_FILE.read_text(encoding="utf-8").splitlines()][:2], ["f1.mp4", "f2-new.mp4"])

    def test_rename_skips_collisions_and_keeps_others(self):
        self.live["f3"]["name"] = "moved-elsewhere.mp4"
        self.app.start_rename([{"id": "f1", "kind": "file", "name": "f2.mp4"}, {"id": "f3", "kind": "file", "name": "f3-new.mp4"}, {"id": "ad1", "kind": "file", "name": "ad1.png"}])
        snap = self.wait_done()
        self.assertEqual((snap["ok"], snap["skipped"]), (1, 2))
        reasons = " | ".join(f["reason"] for f in snap["failed"])
        self.assertIn("重名", reasons)
        self.assertIn("扫描之后被改名或移动过", reasons)
        self.assertEqual(self.live["f1"]["name"], "kcf9.com-f1.mp4")

    def test_rename_folder_updates_paths(self):
        self.app.start_rename([{"id": "B", "kind": "folder", "name": "B"}])
        snap = self.wait_done()
        self.assertEqual((snap["ok"], snap["error"]), (1, ""))
        self.assertEqual(self.app.index.path_of("B"), "/A/B")
        self.assertEqual(self.app.record("file", "b1")["path"], "/A/B/b1.mp4")
        self.assertEqual(self.app.nav("A")["folders"][0]["name"], "B")

    def test_rename_persisted_on_reload(self):
        self.app.start_rename([{"id": "f1", "kind": "file", "name": "f1.mp4"}])
        self.wait_done()
        self.assertEqual(pi.Index().file_by_id["f1"]["name"], "f1.mp4")

    def test_nav_carries_analysis(self):
        files = {x["id"]: x for x in self.app.nav("")["files"]}
        self.assertEqual(files["f1"]["clean"], "f1.mp4")
        self.assertEqual(files["f1"]["marks"], [[0, 8]])
        self.assertTrue(files["ad1"]["ad"])
        self.assertFalse(files["f2"]["ad"] or files["f2"]["dirty"])
        inner = self.app.nav("A")["folders"][0]
        self.assertEqual((inner["clean"], inner["marks"]), ("B", [[0, 7]]))
        full = self.app.peek("A", full=True)
        self.assertEqual([(x["name"], x["rel"]) for x in full["items"]], [("2048.cc-B", ""), ("a2.mp4", ""), ("2048.cc-a1.mp4", ""), ("b1.mp4", "/2048.cc-B")])
        self.assertEqual((full["stats"]["files"], full["stats"]["folders"], full["stats"]["size"]), (3, 1, 350))
        self.assertEqual(self.app.peek("A")["total"], 3)

    def test_ai_scan_and_overlay(self):
        async def fake_chat(cfg, messages):
            items = json.loads(messages[1]["content"])["items"]
            return json.dumps({"items": [{"i": it["i"], "ad": "广告" in it["name"], "clean": "", "reason": "测试"} for it in items]})

        pikpak_ai.save_config("https://example.invalid/v1", "fake-model", "sk-test")
        with mock.patch.object(pikpak_ai, "chat", fake_chat):
            self.live["f2"]["name"] = self.app.index.file_by_id["f2"]["name"] = "广告 f2.mp4"
            self.client = FakeClient(self.live)
            started = self.app.start_ai("", "level", False)
            self.assertEqual(started["type"], "ai")
            snap = self.wait_done()
            self.assertEqual((snap["ok"], snap["error"]), (started["total"], ""))
            self.assertGreaterEqual(len(pikpak_ai.load_results()), 8)
            files = {x["name"]: x for x in self.app.nav("")["files"]}
            self.assertTrue(files["广告 f2.mp4"]["ad"] and files["广告 f2.mp4"]["reasons"][-1] == "AI：测试")
            done = self.app.start_ai("", "level", False)
            self.assertEqual((done["total"], done["state"]), (0, "done"))
        self.assertEqual(self.app.stats()["ai_ready"], True)
        self.assertNotIn("sk-test", json.dumps(pikpak_ai.public_config()))

    def test_ai_scan_aborts_when_model_fails(self):
        async def fake_chat(cfg, messages):
            raise pikpak_ai.AIError("AI 接口返回 401：bad key")

        pikpak_ai.save_config("https://example.invalid/v1", "fake-model", "sk-test")
        with mock.patch.object(pikpak_ai, "chat", fake_chat):
            self.app.start_ai("", "level", False)
            snap = self.wait_done()
        self.assertIn("401", snap["error"])
        self.assertEqual(snap["ok"], 0)
        with self.assertRaises(pikpak_ai.AIError):
            pikpak_ai.save_config("", "")
            self.app.start_ai("", "level", False)

    def test_http_flow(self):
        self.client = FakeClient(self.live, delay=0.25)
        token = "test-token"
        server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        ui.Handler.app = self.app
        ui.Handler.token = token
        ui.Handler.hosts = frozenset({f"127.0.0.1:{server.server_address[1]}"})
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def call(method, path, body=None, with_token=True, ctype="application/json"):
            req = Request(base + path, method=method, data=(json.dumps(body).encode() if body is not None else None))
            if ctype:
                req.add_header("Content-Type", ctype)
            if with_token:
                req.add_header("X-Token", token)
            try:
                with urlopen(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read())
            except HTTPError as err:
                with err:
                    return err.code, json.loads(err.read())

        def wait_idle():
            deadline = time.time() + 30
            while time.time() < deadline:
                snap = call("GET", "/api/job")[1]["job"]
                if snap is None or snap["state"] == "done":
                    return snap
                time.sleep(0.05)
            self.fail("HTTP 任务超时未完成")

        async def fake_chat(cfg, messages):
            return "正常"

        try:
            self.assertEqual(call("GET", "/api/nav", with_token=False)[0], 403)
            self.assertEqual(call("POST", "/api/trash", {"ids": ["A"], "kind": "nope"})[0], 400)
            self.assertEqual(call("POST", "/api/trash", {"ids": ["A"], "kind": "folder"}, ctype="text/plain")[0], 415)
            self.assertEqual(call("POST", "/api/rename", {"items": [{"id": "f1", "kind": "file", "name": "a/b.mp4"}]})[0], 400)
            self.assertEqual(call("POST", "/api/rename", {"items": [{"id": "f1", "kind": "file", "name": "x.mp4"}, {"id": "A", "kind": "folder", "name": "x"}]})[0], 400)
            self.assertEqual(call("POST", "/api/ai/scan", {"parent": "", "scope": "level"})[0], 400)
            status, started = call("POST", "/api/trash", {"ids": ["A", "C", "E"], "kind": "folder"})
            self.assertEqual(status, 200)
            self.assertIn(started["state"], ("running", "done"))
            self.assertEqual(call("POST", "/api/trash", {"ids": ["f1"], "kind": "file"})[0], 409)
            self.assertEqual(call("POST", "/api/rename", {"items": [{"id": "f1", "kind": "file", "name": "x.mp4"}]})[0], 409)
            snap = wait_idle()
            self.assertEqual((snap["ok"], snap["skipped"]), (2, 1))
            self.assertEqual(sorted(self.client.trashed), ["A", "C"])
            self.assertEqual(call("POST", "/api/rename", {"items": [{"id": "f1", "kind": "file", "name": "f1.mp4"}]})[0], 200)
            self.assertEqual(wait_idle()["ok"], 1)
            self.assertEqual(self.live["f1"]["name"], "f1.mp4")
            self.assertEqual(call("POST", "/api/ai/config", {"base_url": "https://example.invalid/v1", "model": "m1", "api_key": "sk-1234567890abcdef"})[0], 200)
            cfg = call("GET", "/api/ai/config")[1]
            self.assertEqual((cfg["api_key_set"], cfg["api_key_masked"]), (True, "sk-****cdef"))
            with mock.patch.object(pikpak_ai, "chat", fake_chat):
                self.assertEqual(call("POST", "/api/ai/test", {}), (200, {"ok": True, "reply": "正常"}))
            self.assertEqual(call("GET", "/api/stats")[1]["ai_ready"], True)
            self.assertEqual(call("GET", "/api/peek?id=nope&full=1")[1]["total"], 0)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
