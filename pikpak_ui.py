import asyncio
import hmac
import json
import os
import secrets
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pikpak_dedup as pd
from pikpak_index import ROOT, Index, write_size_csv

STATIC = Path(__file__).resolve().parent / "static" / "index.html"
MAX_IDS = 5000
KINDS = ("folder", "file")
VERIFY_CONCURRENCY = 4
TRASH_BATCH = 50
GONE_HINTS = ("not_found", "not found", "not exist", "no such")
READONLY = os.environ.get("PIKPAK_UI_READONLY") == "1"
JOB_FIELDS = ("id", "kind", "state", "total", "checked", "trashed", "skipped", "current", "phase", "error", "started", "finished")


class App:
    def __init__(self):
        self.index = Index()
        self.lock = threading.RLock()
        self.client = None
        self.job = None
        self.job_lock = threading.RLock()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        files = pd.DATA_DIR / "files.jsonl"
        self.scanned_at = datetime.fromtimestamp(files.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if files.exists() else ""

    async def _guard(self, coro):
        try:
            return await coro
        except SystemExit as e:
            raise RuntimeError(str(e) or "操作被中止") from None

    def spawn(self, coro):
        return asyncio.run_coroutine_threadsafe(self._guard(coro), self.loop)

    async def ensure_client(self):
        if self.client is None:
            self.client = await pd.get_client()
        return self.client

    def nav(self, parent_id):
        with self.lock:
            if parent_id not in self.index.folders:
                parent_id = ROOT
            chain, cur = [], parent_id
            while cur in self.index.folders:
                chain.append({"id": cur, "name": self.index.folders[cur]["name"]})
                cur = self.index.folders[cur]["parent_id"]
            return {
                "parent": parent_id,
                "path": self.index.path_of(parent_id) if parent_id != ROOT else "",
                "crumb": [{"id": "", "name": "根目录"}] + list(reversed(chain)),
                "folders": self.index.level(parent_id),
                "files": self.index.files_level(parent_id),
            }

    def peek(self, fid):
        with self.lock:
            if fid not in self.index.folders:
                return {"items": [], "total": 0}
            items, total = self.index.peek(fid)
            return {"items": items, "total": total}

    def stats(self):
        with self.lock:
            return {
                "scanned_at": self.scanned_at,
                "folders": len(self.index.folders),
                "size": self.index.size.get(ROOT, 0),
                "count": self.index.count.get(ROOT, 0),
            }

    def has(self, kind, fid):
        if kind == "file":
            return fid in self.index.file_by_id
        return fid in self.index.folders

    def record(self, kind, fid):
        with self.lock:
            if kind == "file":
                f = self.index.file_by_id.get(fid)
                return self.index.file_info(f) if f else None
            if fid not in self.index.folders:
                return None
            info = self.index.info(fid)
            info["parent_id"] = self.index.folders[fid]["parent_id"]
            return info

    def discard(self, kind, fid):
        with self.lock:
            if kind == "file":
                self.index.remove_file(fid)
            else:
                self.index.remove_folder(fid)

    def job_set(self, job, **fields):
        with self.job_lock:
            job.update(fields)

    def job_bump(self, job, field, delta=1):
        with self.job_lock:
            job[field] += delta

    def job_add(self, job, field, item):
        with self.job_lock:
            job[field].append(item)

    async def verify(self, client, kind, info):
        try:
            live = await pd.api(client, client.offline_file_info, info["id"], retries=2)
        except pd.AuthError:
            raise
        except Exception as e:
            if any(h in str(e).lower() for h in GONE_HINTS):
                return "gone", "线上已不存在"
            return "bad", f"线上查询失败：{e}"
        if live.get("trashed"):
            return "gone", "已在回收站中"
        if ("folder" in (live.get("kind") or "")) != (kind == "folder"):
            return "bad", "线上类型已变化，已跳过"
        if (live.get("name") or "") != info["name"] or (live.get("parent_id") or "") != (info["parent_id"] or ""):
            return "bad", "扫描之后被改名或移动过，已跳过（重新扫描后才会更新）"
        return "ok", ""

    def commit(self, kind, info):
        target = pd.TRASHED_FILE if kind == "file" else pd.TRASHED_FOLDERS_FILE
        pd.append_jsonl(target, [{"id": info["id"], "path": info["path"], "size": info["size"], "time": pd.now_iso()}])
        self.discard(kind, info["id"])

    async def trash_batch(self, client, infos):
        reasons = [""] * len(infos)
        try:
            await pd.api(client, client.delete_to_trash, [info["id"] for info in infos], retries=2, backoff=1.0)
        except pd.AuthError:
            raise
        except Exception as e:
            pd.log(f"批量移入回收站失败，改为逐个处理：{e}")
            for i, info in enumerate(infos):
                try:
                    await pd.api(client, client.delete_to_trash, [info["id"]], retries=3)
                except pd.AuthError:
                    raise
                except Exception as e2:
                    reasons[i] = f"移入回收站失败：{e2}"
        return reasons

    async def flush(self, client, job, verified):
        if not verified:
            return
        kind = job["kind"]
        self.job_set(job, phase="trash")
        for info, reason in zip(verified, await self.trash_batch(client, verified)):
            if reason:
                self.job_add(job, "failed", {"id": info["id"], "name": info["name"], "reason": reason})
                self.job_bump(job, "skipped")
            else:
                self.commit(kind, info)
                self.job_add(job, "ok", {"id": info["id"], "name": info["name"], "size": info["size"]})
                self.job_bump(job, "trashed")
        verified.clear()
        self.job_set(job, phase="verify")

    async def run_job(self, job, ids):
        kind = job["kind"]
        verified = []
        try:
            client = await self.ensure_client()
            for i in range(0, len(ids), VERIFY_CONCURRENCY):
                records = [(fid, self.record(kind, fid)) for fid in ids[i : i + VERIFY_CONCURRENCY]]
                results = await asyncio.gather(
                    *(self.verify(client, kind, info) for _, info in records if info), return_exceptions=True
                )
                it = iter(results)
                for fid, info in records:
                    res = next(it) if info else ("gone", "已不在列表中")
                    if isinstance(res, pd.AuthError):
                        raise res
                    if isinstance(res, BaseException):
                        res = ("bad", f"核对出错：{res}")
                    state, reason = res
                    if state == "ok":
                        verified.append(info)
                    else:
                        if state == "gone":
                            self.discard(kind, fid)
                        self.job_add(job, "failed", {"id": fid, "name": info["name"] if info else fid, "reason": reason})
                        self.job_bump(job, "skipped")
                    self.job_set(job, current=info["name"] if info else fid)
                    self.job_bump(job, "checked")
                if len(verified) >= TRASH_BATCH:
                    await self.flush(client, job, verified)
                await asyncio.sleep(0.12)
            await self.flush(client, job, verified)
        except BaseException as e:
            hint = "\n在终端重新登录后，回到本页面直接重试即可，无需重启工具。" if isinstance(e, pd.AuthError) else ""
            self.job_set(job, error=(str(e) or type(e).__name__) + hint)
            self.client = None
        finally:
            self.job_set(job, state="done", phase="done", current="", finished=time.time())

    def snapshot(self):
        with self.job_lock:
            if self.job is None:
                return None
            out = {k: self.job[k] for k in JOB_FIELDS}
            out["ok"] = self.job["ok"][-30:]
            out["failed"] = self.job["failed"][-30:]
            return out

    def start_trash(self, kind, ids):
        with self.job_lock:
            if self.job is not None and self.job["state"] == "running":
                return None
            with self.lock:
                valid = [i for i in dict.fromkeys(ids) if self.has(kind, i)]
            job = {
                "id": secrets.token_hex(6),
                "kind": kind,
                "state": "running",
                "total": len(valid),
                "checked": 0,
                "trashed": 0,
                "skipped": 0,
                "current": "",
                "phase": "verify",
                "error": "",
                "ok": [],
                "failed": [],
                "started": time.time(),
                "finished": 0.0,
            }
            self.job = job
            if valid:
                self.spawn(self.run_job(job, valid))
            else:
                job.update(state="done", phase="done", finished=time.time())
            return self.snapshot()


class Handler(BaseHTTPRequestHandler):
    server_version = "PikPakCleaner"
    app = None
    token = ""
    hosts = frozenset()

    def log_message(self, *args):
        pass

    def send_body(self, status, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, bytes):
            data = body
        elif ctype.startswith("application/json"):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            data = str(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def fail(self, status, error):
        self.send_body(status, {"error": error})

    def report(self, where):
        pd.log(f"处理请求出错（{where}）：\n{traceback.format_exc()}")
        self.fail(500, "服务器内部错误，详情见运行日志")

    def page_token_ok(self, query):
        return self.headers.get("Host", "") in self.hosts and hmac.compare_digest((query.get("t") or [""])[0], self.token)

    def api_token_ok(self):
        return self.headers.get("Host", "") in self.hosts and hmac.compare_digest(self.headers.get("X-Token", ""), self.token)

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        try:
            if url.path == "/favicon.ico":
                self.send_body(204, b"")
                return
            if url.path == "/":
                if not self.page_token_ok(query):
                    self.send_body(403, "<h1>403</h1><p>链接无效，请运行  python pikpak_dedup.py ui  重新打开。</p>", "text/html; charset=utf-8")
                    return
                if not STATIC.exists():
                    self.fail(500, f"缺少页面文件：{STATIC}")
                    return
                self.send_body(200, STATIC.read_bytes(), "text/html; charset=utf-8")
                return
            if not self.api_token_ok():
                self.fail(403, "令牌无效")
                return
            if url.path == "/api/nav":
                self.send_body(200, self.app.nav((query.get("parent") or [""])[0]))
            elif url.path == "/api/peek":
                self.send_body(200, self.app.peek((query.get("id") or [""])[0]))
            elif url.path == "/api/stats":
                self.send_body(200, self.app.stats())
            elif url.path == "/api/job":
                self.send_body(200, {"job": self.app.snapshot()})
            else:
                self.fail(404, "未知接口")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            self.report(f"GET {url.path}")

    def do_POST(self):
        url = urlparse(self.path)
        try:
            if not self.api_token_ok():
                self.fail(403, "令牌无效")
                return
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self.fail(415, "只接受 JSON")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self.fail(400, "请求体不是合法 JSON")
                return
            if url.path == "/api/trash":
                ids = body.get("ids") if isinstance(body, dict) else None
                kind = body.get("kind") if isinstance(body, dict) else None
                if not isinstance(ids, list) or len(ids) > MAX_IDS or not all(isinstance(i, str) for i in ids):
                    self.fail(400, f"ids 必须是最多 {MAX_IDS} 个字符串的列表")
                    return
                if kind not in KINDS:
                    self.fail(400, "kind 必须是 folder 或 file")
                    return
                if READONLY:
                    self.fail(403, "只读模式：未执行任何删除")
                    return
                started = self.app.start_trash(kind, ids)
                if started is None:
                    self.fail(409, "已有删除任务在执行，请等它完成")
                    return
                self.send_body(200, started)
            elif url.path == "/api/shutdown":
                self.send_body(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self.fail(404, "未知接口")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            self.report(f"POST {url.path}")


def serve(port=8765, open_browser=True):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    app = App()
    index = app.index
    top = index.level(ROOT)
    pd.log(
        f"已加载扫描缓存（{app.scanned_at}）：{len(index.folders):,} 个文件夹，"
        f"{index.count.get(ROOT, 0):,} 个文件，共 {pd.human(index.size.get(ROOT, 0))}"
    )
    pd.log(f"第 1 层 {len(top)} 个文件夹；第 2 层共 {sum(len(index.children.get(f['id'], ())) for f in top):,} 个")
    n = write_size_csv(index, pd.DATA_DIR / "folders_by_size.csv", 2)
    pd.log(f"已导出第 1-2 层文件夹大小排名（{n:,} 行）：{pd.DATA_DIR / 'folders_by_size.csv'}")
    token = secrets.token_urlsafe(24)
    httpd = None
    for candidate in range(port, port + 21):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        sys.exit(f"端口 {port} 起连续 20 个都被占用，无法启动")
    Handler.app = app
    Handler.token = token
    Handler.hosts = frozenset({f"127.0.0.1:{httpd.server_address[1]}", f"localhost:{httpd.server_address[1]}"})
    url = f"http://127.0.0.1:{httpd.server_address[1]}/?t={token}"
    pd.log(f"文件夹清理工具已启动：{url}")
    if READONLY:
        pd.log("当前为只读模式（PIKPAK_UI_READONLY=1）：所有删除请求都会被拒绝。")
    pd.log("用完请在网页里点「退出工具」，或在此按 Ctrl+C 停止。")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        pd.log("工具已停止。")
