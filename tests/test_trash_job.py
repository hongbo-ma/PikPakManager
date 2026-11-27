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

import pikpak_dedup as pd
import pikpak_index as pi
import pikpak_ui as ui
from pikpakapi import PikpakException


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")


class FakeClient:
    def __init__(self, live, delay=0.01, fail_batch=False, auth_error=False):
        self.live = live
        self.delay = delay
        self.fail_batch = fail_batch
        self.auth_error = auth_error
        self.trashed = []
        self.calls = []

    async def offline_file_info(self, fid):
        await asyncio.sleep(self.delay)
        if self.auth_error:
            raise PikpakException("access token has expired")
        self.calls.append(("info", fid))
        if fid not in self.live:
            raise PikpakException("File or folder is not found")
        item = dict(self.live[fid], id=fid, trashed=fid in self.trashed)
        return item

    async def delete_to_trash(self, ids):
        await asyncio.sleep(self.delay)
        self.calls.append(("trash", tuple(ids)))
        if self.fail_batch and len(ids) > 1:
            raise PikpakException("batch rejected")
        self.trashed.extend(ids)


class TrashJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pikpak_job_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        data = self.tmp / "data"
        data.mkdir()
        for name in ("TRASHED_FILE", "TRASHED_FOLDERS_FILE", "TOKEN_FILE", "RESTORED_FILE", "PLAN_FILE", "CSV_FILE"):
            self.patch(pd, name, data / (name.lower() + ".jsonl"))
        self.patch(pd, "DATA_DIR", data)
        self.patch(pi, "DATA_DIR", data)
        self.patch(pi, "FOLDERS_FILE", data / "folders.jsonl")
        self.patch(pi, "TRASHED_FILE", pd.TRASHED_FILE)
        self.patch(pi, "TRASHED_FOLDERS_FILE", pd.TRASHED_FOLDERS_FILE)
        self.patch(pd, "get_client", self.get_client)
        self.patch(ui, "READONLY", False)
        pd.TOKEN_FILE.write_text("{}", encoding="utf-8")
        write_jsonl(
            pi.FOLDERS_FILE,
            [
                {"id": "A", "name": "A", "parent_id": ""},
                {"id": "B", "name": "B", "parent_id": "A"},
                {"id": "C", "name": "C", "parent_id": ""},
                {"id": "D", "name": "D", "parent_id": ""},
                {"id": "E", "name": "E", "parent_id": ""},
            ],
        )
        write_jsonl(
            data / "files.jsonl",
            [
                {"id": "a1", "name": "a1.mp4", "parent_id": "A", "kind": "drive#file", "size": 100, "hash": "h1", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "a2", "name": "a2.mp4", "parent_id": "A", "kind": "drive#file", "size": 200, "hash": "h2", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "b1", "name": "b1.mp4", "parent_id": "B", "kind": "drive#file", "size": 50, "hash": "h3", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "c1", "name": "c1.mp4", "parent_id": "C", "kind": "drive#file", "size": 1000, "hash": "h4", "created_time": "2024-01-01T00:00:00+08:00"},
                {"id": "f1", "name": "f1.mp4", "parent_id": "", "kind": "drive#file", "size": 10, "hash": "h5", "created_time": "2024-02-03T00:00:00+08:00"},
                {"id": "f2", "name": "f2.mp4", "parent_id": "", "kind": "drive#file", "size": 20, "hash": "h6", "created_time": "2024-02-03T00:00:00+08:00"},
                {"id": "f3", "name": "f3.mp4", "parent_id": "", "kind": "drive#file", "size": 30, "hash": "h7", "created_time": "2024-02-03T00:00:00+08:00"},
                {"id": "f4", "name": "f4.mp4", "parent_id": "", "kind": "drive#file", "size": 40, "hash": "h8", "created_time": "2024-02-03T00:00:00+08:00"},
            ],
        )
        self.live = {
            "A": {"name": "A", "parent_id": "", "kind": "drive#folder"},
            "B": {"name": "B", "parent_id": "A", "kind": "drive#folder"},
            "C": {"name": "C", "parent_id": "", "kind": "drive#folder"},
            "E": {"name": "renamed", "parent_id": "", "kind": "drive#folder"},
            "a1": {"name": "a1.mp4", "parent_id": "A", "kind": "drive#file"},
            "f1": {"name": "f1.mp4", "parent_id": "", "kind": "drive#file"},
            "f2": {"name": "f2.mp4", "parent_id": "", "kind": "drive#file"},
            "f3": {"name": "f3.mp4", "parent_id": "C", "kind": "drive#file"},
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
        self.fail("删除任务超时未完成（疑似死锁）")

    def test_folder_job(self):
        before = self.app.index.size[""]
        self.assertIsNotNone(self.app.start_trash("folder", ["A", "B", "C", "D", "E", "nope"]))
        snap = self.wait_done()
        self.assertEqual((snap["total"], snap["trashed"], snap["skipped"]), (5, 3, 2))
        self.assertEqual(snap["error"], "")
        self.assertEqual(sorted(self.client.trashed), ["A", "B", "C"])
        self.assertEqual(set(self.app.index.folders), {"E"})
        self.assertEqual(self.app.index.size[""], before - 350 - 1000)
        self.assertEqual([json.loads(l)["id"] for l in pd.TRASHED_FOLDERS_FILE.read_text(encoding="utf-8").splitlines()], ["A", "B", "C"])
        self.assertTrue(pd.TOKEN_FILE.exists())

    def test_second_job_rejected_while_running(self):
        self.client = FakeClient(self.live, delay=0.3)
        self.assertIsNotNone(self.app.start_trash("file", ["f1", "f2"]))
        self.assertIsNone(self.app.start_trash("file", ["f3"]))
        self.assertEqual(self.wait_done()["trashed"], 2)
        self.assertIsNotNone(self.app.start_trash("file", ["f3"]))
        self.assertEqual(self.wait_done()["trashed"], 0)

    def test_file_job(self):
        before = self.app.index.size[""]
        self.app.start_trash("file", ["f1", "f2", "f3", "f4"])
        snap = self.wait_done()
        self.assertEqual((snap["total"], snap["trashed"], snap["skipped"]), (4, 2, 2))
        self.assertEqual(sorted(self.client.trashed), ["f1", "f2"])
        self.assertEqual(set(self.app.index.file_by_id), {"a1", "a2", "b1", "c1", "f3"})
        self.assertEqual(self.app.index.size[""], before - 70)
        self.assertEqual([x["id"] for x in self.app.nav("")["files"]], ["f3"])
        self.assertEqual(len(pd.TRASHED_FILE.read_text(encoding="utf-8").splitlines()), 2)

    def test_batch_failure_falls_back_to_single(self):
        self.client = FakeClient(self.live, fail_batch=True)
        self.app.start_trash("file", ["f1", "f2"])
        snap = self.wait_done()
        self.assertEqual((snap["trashed"], snap["skipped"]), (2, 0))
        self.assertIn(("trash", ("f1", "f2")), self.client.calls)
        self.assertIn(("trash", ("f1",)), self.client.calls)
        self.assertIn(("trash", ("f2",)), self.client.calls)

    def test_auth_failure_ends_job_and_keeps_loop_alive(self):
        self.client = FakeClient(self.live, auth_error=True)
        self.app.start_trash("file", ["f1"])
        snap = self.wait_done()
        self.assertIn("鉴权失败", snap["error"])
        self.assertEqual(snap["trashed"], 0)
        self.assertFalse(pd.TOKEN_FILE.exists())
        self.assertIn("f1", self.app.index.file_by_id)
        self.client = FakeClient(self.live)
        self.app.start_trash("file", ["f1"])
        self.assertEqual(self.wait_done()["trashed"], 1)

    def test_http_flow(self):
        self.client = FakeClient(self.live, delay=0.25)
        token = "test-token"
        server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        ui.Handler.app = self.app
        ui.Handler.token = token
        ui.Handler.hosts = frozenset({f"127.0.0.1:{server.server_address[1]}"})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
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

        try:
            self.assertEqual(call("GET", "/api/nav", with_token=False)[0], 403)
            self.assertEqual(call("POST", "/api/trash", {"ids": ["A"], "kind": "nope"})[0], 400)
            self.assertEqual(call("POST", "/api/trash", {"ids": ["A"], "kind": "folder"}, ctype="text/plain")[0], 415)
            status, started = call("POST", "/api/trash", {"ids": ["A", "C", "E"], "kind": "folder"})
            self.assertEqual(status, 200)
            self.assertIn(started["state"], ("running", "done"))
            status, _ = call("POST", "/api/trash", {"ids": ["f1"], "kind": "file"})
            self.assertEqual(status, 409)
            deadline = time.time() + 30
            while time.time() < deadline:
                snap = call("GET", "/api/job")[1]["job"]
                if snap["state"] == "done":
                    break
                time.sleep(0.05)
            self.assertEqual((snap["trashed"], snap["skipped"]), (2, 1))
            self.assertEqual(sorted(self.client.trashed), ["A", "C"])
            self.assertEqual(call("GET", "/api/nav")[1]["files"][0]["name"], "f4.mp4")
            self.assertIsNotNone(call("POST", "/api/trash", {"ids": ["f1"], "kind": "file"})[1]["id"])
            deadline = time.time() + 30
            while time.time() < deadline and call("GET", "/api/job")[1]["job"]["state"] != "done":
                time.sleep(0.05)
            self.assertEqual(sorted(self.client.trashed), ["A", "C", "f1"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
