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

import pikpak_ads as ads
import pikpak_ai
import pikpak_dedup as pd
from pikpak_index import ROOT, Index, write_size_csv

STATIC = Path(__file__).resolve().parent / "static" / "index.html"
MAX_IDS = 5000
KINDS = ("folder", "file")
SCOPES = ("level", "all")
VERIFY_CONCURRENCY = 4
TRASH_BATCH = 50
PEEK_LIMIT = 2000
GONE_HINTS = ("not_found", "not found", "not exist", "no such")
READONLY = os.environ.get("PIKPAK_UI_READONLY") == "1"
JOB_FIELDS = ("id", "type", "kind", "state", "total", "checked", "ok", "skipped", "current", "phase", "error", "started", "finished")


class App:
    def __init__(self):
        self.index = Index()
        self.lock = threading.RLock()
        self.client = None
        self.rename_mode = None
        self.job = None
        self.job_lock = threading.RLock()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.ai_results = pikpak_ai.load_results()
        self._ad_cache = {}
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

    def ai_of(self, kind, name, size):
        rec = self.ai_results.get(pikpak_ai.result_key(kind, name, size))
        if not rec:
            return None
        return {"ad": bool(rec.get("ad")), "clean": pikpak_ai.sanitize_clean(name, rec.get("clean", ""), kind == "folder"), "reason": rec.get("reason", "")}

    def merge(self, kind, info, analysis):
        ai = self.ai_of(kind, info["name"], info["size"])
        clean = (ai["clean"] if ai and ai["clean"] else "") or analysis["clean"]
        reasons = list(analysis["reasons"])
        if ai and (ai["ad"] or ai["clean"]) and ai["reason"]:
            reasons.append(f"AI：{ai['reason']}")
        info.update(
            ad=analysis["ad"] or bool(ai and ai["ad"]),
            reasons=reasons,
            clean=clean,
            source=("ai" if ai and ai["clean"] else "rules") if clean else "",
            dirty=analysis["dirty"] or bool(clean),
            marks=analysis["marks"],
            note="" if clean else analysis["note"],
        )
        return info

    def decorate_file(self, f):
        return self.merge("file", self.index.file_info(f), ads.analyze_cached(f.get("name", ""), f.get("size", 0), False, self.index.spread_of(f)))

    def file_is_ad(self, f):
        fid = f.get("id")
        if fid not in self._ad_cache:
            self._ad_cache[fid] = self.decorate_file(f)["ad"]
        return self._ad_cache[fid]

    def decorate_folder(self, info):
        info = self.merge("folder", info, ads.analyze_cached(info["name"], 0, True, 1))
        info["ad_files"] = sum(1 for f in self.index.iter_files(info["id"]) if self.file_is_ad(f))
        return info

    def nav(self, parent_id):
        with self.lock:
            if parent_id not in self.index.folders:
                parent_id = ROOT
            chain, cur = [], parent_id
            while cur in self.index.folders:
                chain.append({"id": cur, "name": self.index.folders[cur]["name"]})
                cur = self.index.folders[cur]["parent_id"]
            folders = [self.decorate_folder(x) for x in self.index.level(parent_id)]
            files = [self.decorate_file(self.index.file_by_id[x["id"]]) for x in self.index.files_level(parent_id)]
            level_targets = [("folder", f["name"], 0) for f in folders] + [("file", x["name"], x["size"]) for x in files]
            nested = [("file", f.get("name", ""), f.get("size", 0)) for f in self.index.iter_files(parent_id)]
            pending = lambda targets: sum(1 for t in set(targets) if pikpak_ai.result_key(*t) not in self.ai_results)
            cfg = pikpak_ai.load_config()
            return {
                "parent": parent_id,
                "crumb": [{"id": "", "name": "根目录"}] + list(reversed(chain)),
                "folders": folders,
                "files": files,
                "ai": {
                    "ready": pikpak_ai.is_ready(cfg),
                    "model": cfg.get("model", ""),
                    "pending_level": pending(level_targets),
                    "pending_all": pending(level_targets + nested),
                    "analyzed": len(level_targets) - pending(level_targets),
                },
            }

    def peek(self, fid, full=False):
        with self.lock:
            idx = self.index
            if fid not in idx.folders:
                return {"items": [], "total": 0}
            if not full:
                items, total = idx.peek(fid)
                return {"items": [dict(it, marks=ads.analyze_cached(it["name"], it["size"], it["kind"] == "folder", 1)["marks"]) for it in items], "total": total}
            base = idx.path_of(fid)
            items = []
            for cid in idx.children.get(fid, ()):
                cname = idx.folders[cid]["name"]
                items.append({"name": cname, "size": idx.size.get(cid, 0), "kind": "folder", "rel": "", "marks": ads.analyze_cached(cname, 0, True, 1)["marks"]})
            files = 0
            for f in idx.iter_files(fid):
                d = self.decorate_file(f)
                rel = d["path"][len(base):] if d["path"].startswith(base) else "/" + d["name"]
                items.append({"name": d["name"], "size": d["size"], "kind": "file", "rel": rel.rpartition("/")[0], "ad": d["ad"], "marks": d["marks"]})
                files += 1
            items.sort(key=lambda x: (x["rel"], x["kind"] != "folder", -x["size"]))
            ad_files = sum(1 for x in items if x["kind"] == "file" and x["ad"])
            return {
                "items": items[:PEEK_LIMIT],
                "total": len(items),
                "truncated": len(items) > PEEK_LIMIT,
                "stats": {"files": files, "folders": len(items) - files, "size": idx.size.get(fid, 0), "ad_files": ad_files},
            }

    def folder_info(self, f):
        return self.merge("folder", {"id": f["id"], "name": f["name"], "size": 0}, ads.analyze_cached(f["name"], 0, True, 1))

    def stats(self):
        with self.lock:
            ad_files = sum(1 for f in self.index.file_by_id.values() if self.file_is_ad(f))
            return {
                "scanned_at": self.scanned_at,
                "folders": len(self.index.folders),
                "size": self.index.size.get(ROOT, 0),
                "count": self.index.count.get(ROOT, 0),
                "ad_files": ad_files,
                "ai_ready": pikpak_ai.is_ready(),
                "ai_analyzed": len(self.ai_results),
                "to_rename_folders": sum(1 for f in self.index.folders.values() if self.folder_info(f)["clean"]),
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
            self._ad_cache.pop(fid, None)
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

    def job_fail(self, job, fid, name, reason):
        self.job_add(job, "failed", {"id": fid, "name": name, "reason": reason})
        self.job_bump(job, "skipped")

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

    async def verify_groups(self, client, job, pairs):
        verified = []
        for i in range(0, len(pairs), VERIFY_CONCURRENCY):
            group = [(item, new, self.record(job["kind"], item)) for item, new in pairs[i : i + VERIFY_CONCURRENCY]]
            results = await asyncio.gather(*(self.verify(client, job["kind"], info) for _, _, info in group if info), return_exceptions=True)
            found = iter(results)
            for item, new, info in group:
                res = next(found) if info else ("gone", "已不在列表中")
                if isinstance(res, pd.AuthError):
                    raise res
                if isinstance(res, BaseException):
                    res = ("bad", f"核对出错：{res}")
                state, reason = res
                if state == "ok":
                    verified.append((info, new))
                else:
                    if state == "gone":
                        self.discard(job["kind"], item)
                    self.job_fail(job, item, info["name"] if info else item, reason)
                self.job_set(job, current=info["name"] if info else item)
                self.job_bump(job, "checked")
            yield verified
            verified = []
            await asyncio.sleep(0.12)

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

    async def flush_trash(self, client, job, verified):
        if not verified:
            return
        self.job_set(job, phase="trash")
        infos = [info for info, _ in verified]
        for info, reason in zip(infos, await self.trash_batch(client, infos)):
            if reason:
                self.job_fail(job, info["id"], info["name"], reason)
            else:
                self.commit(job["kind"], info)
                self.job_add(job, "ok_items", {"id": info["id"], "name": info["name"]})
                self.job_bump(job, "ok")
        del verified[:]
        self.job_set(job, phase="verify")

    async def rename_one(self, client, kind, info, new):
        candidates = [new]
        if kind == "file":
            stem, ext = ads.split_name(new)
            if ext:
                if self.rename_mode == "stem":
                    candidates = [stem]
                elif self.rename_mode is None:
                    candidates = [new, stem]
        for cand in candidates:
            try:
                res = await pd.api(client, client.file_rename, info["id"], cand, retries=3)
                got = res.get("name") if isinstance(res, dict) else None
                if got is None:
                    got = (await pd.api(client, client.offline_file_info, info["id"], retries=2)).get("name")
            except pd.AuthError:
                raise
            except Exception as e:
                return f"改名失败：{e}"
            if got == new:
                self.rename_mode = "full" if cand == new else "stem"
                pd.append_jsonl(pd.RENAMED_FILE, [{"id": info["id"], "kind": kind, "old": info["name"], "new": new, "time": pd.now_iso()}])
                with self.lock:
                    self._ad_cache.pop(info["id"], None)
                    self.index.rename(kind, info["id"], new)
                return ""
        return f"改名后名称不符：{got}"

    async def flush_rename(self, client, job, verified):
        if not verified:
            return
        self.job_set(job, phase="rename")
        seen = set()
        for info, new in verified:
            key = (info["parent_id"], new.casefold())
            if key in seen or self.index.name_taken(job["kind"], info["id"], new):
                reason = "重名：同一目录下已有同名项，或本批次有其他项也改成这个名字"
            else:
                seen.add(key)
                reason = await self.rename_one(client, job["kind"], info, new)
            if reason:
                self.job_fail(job, info["id"], info["name"], reason)
            else:
                self.job_add(job, "ok_items", {"id": info["id"], "name": new})
                self.job_bump(job, "ok")
        del verified[:]
        self.job_set(job, phase="verify")

    def finish_job(self, job, error=None):
        hint = "\n在终端重新登录后，回到本页面直接重试即可，无需重启工具。" if isinstance(error, pd.AuthError) else ""
        self.job_set(job, error=(str(error) or type(error).__name__) + hint if error else "", state="done", phase="done", current="", finished=time.time())
        if error is not None:
            self.client = None
        pd.log(f"任务结束：{job['type']} 共 {job['total']}，成功 {job['ok']}，跳过 {job['skipped']}" + (f"，中断：{job['error']}" if error else ""))

    async def run_job(self, job, ids):
        pending = []
        try:
            client = await self.ensure_client()
            async for verified in self.verify_groups(client, job, [(fid, None) for fid in ids]):
                pending.extend(verified)
                if len(pending) >= TRASH_BATCH:
                    await self.flush_trash(client, job, pending)
            await self.flush_trash(client, job, pending)
        except BaseException as e:
            self.finish_job(job, e)
        else:
            self.finish_job(job)

    async def run_rename(self, job, pairs):
        try:
            client = await self.ensure_client()
            async for verified in self.verify_groups(client, job, pairs):
                await self.flush_rename(client, job, verified)
        except BaseException as e:
            self.finish_job(job, e)
        else:
            self.finish_job(job)

    async def run_ai(self, job, cfg, targets):
        try:
            for i in range(0, len(targets), pikpak_ai.BATCH):
                batch = targets[i : i + pikpak_ai.BATCH]
                try:
                    result = await pikpak_ai.analyze_batch(cfg, [{"name": n, "kind": k, "size": s} for k, n, s in batch])
                except pikpak_ai.AIError as e:
                    raise RuntimeError(f"AI 分析中断：{e}") from None
                with self.lock:
                    for j, target in enumerate(batch):
                        if j in result:
                            self.ai_results[pikpak_ai.result_key(*target)] = result[j]
                    self._ad_cache.clear()
                    pikpak_ai.save_results(self.ai_results)
                for j, target in enumerate(batch):
                    if j in result:
                        self.job_bump(job, "ok")
                    else:
                        self.job_fail(job, "", target[1], "模型没有返回这一项的结果")
                self.job_set(job, current=f"已分析 {min(i + len(batch), len(targets))} / {len(targets)}")
                self.job_bump(job, "checked", len(batch))
                await asyncio.sleep(0.3)
        except BaseException as e:
            self.finish_job(job, e)
        else:
            self.finish_job(job)

    def snapshot(self):
        with self.job_lock:
            if self.job is None:
                return None
            out = {k: self.job[k] for k in JOB_FIELDS}
            out["ok_items"] = self.job["ok_items"][-30:]
            out["failed"] = self.job["failed"][-30:]
            return out

    def new_job(self, jtype, kind):
        job = {
            "id": secrets.token_hex(6),
            "type": jtype,
            "kind": kind,
            "state": "running",
            "total": 0,
            "checked": 0,
            "ok": 0,
            "skipped": 0,
            "current": "",
            "phase": "verify",
            "error": "",
            "ok_items": [],
            "failed": [],
            "started": time.time(),
            "finished": 0.0,
        }
        self.job = job
        return job

    def start_trash(self, kind, ids):
        with self.job_lock:
            if self.job is not None and self.job["state"] == "running":
                return None
            with self.lock:
                valid = [i for i in dict.fromkeys(ids) if self.has(kind, i)]
            job = self.new_job("trash", kind)
            job["total"] = len(valid)
            if valid:
                self.spawn(self.run_job(job, valid))
            else:
                job.update(state="done", phase="done", finished=time.time())
            return self.snapshot()

    def start_rename(self, items):
        with self.job_lock:
            if self.job is not None and self.job["state"] == "running":
                return None
            kind = items[0]["kind"]
            pairs, seen = [], set()
            with self.lock:
                for item in items:
                    info = self.record(kind, item["id"]) if item["id"] not in seen else None
                    if info and info["name"] != item["name"]:
                        seen.add(item["id"])
                        pairs.append((item["id"], item["name"]))
            job = self.new_job("rename", kind)
            job["total"] = len(pairs)
            if pairs:
                self.spawn(self.run_rename(job, pairs))
            else:
                job.update(state="done", phase="done", finished=time.time())
            return self.snapshot()

    def start_ai(self, parent_id, scope, force):
        with self.job_lock:
            if self.job is not None and self.job["state"] == "running":
                return None
            cfg = pikpak_ai.load_config()
            if not pikpak_ai.is_ready(cfg):
                raise pikpak_ai.AIError("尚未配置 AI 模型：请先打开「AI 设置」")
            with self.lock:
                if parent_id not in self.index.folders:
                    parent_id = ROOT
                targets = [("folder", self.index.folders[c]["name"], 0) for c in self.index.children.get(parent_id, ())]
                targets += [("file", self.index.file_by_id[x["id"]].get("name", ""), x["size"]) for x in self.index.files_level(parent_id)]
                if scope == "all":
                    targets += [("file", f.get("name", ""), f.get("size", 0)) for f in self.index.iter_files(parent_id)]
                targets = list(dict.fromkeys(targets))
                if not force:
                    targets = [t for t in targets if pikpak_ai.result_key(*t) not in self.ai_results]
            job = self.new_job("ai", "file")
            job["total"] = len(targets)
            if targets:
                self.spawn(self.run_ai(job, cfg, targets))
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

    def read_json(self):
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            raise ValueError("请求体不是 JSON")
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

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
                self.send_body(200, self.app.peek((query.get("id") or [""])[0], (query.get("full") or [""])[0] == "1"))
            elif url.path == "/api/stats":
                self.send_body(200, self.app.stats())
            elif url.path == "/api/job":
                self.send_body(200, {"job": self.app.snapshot()})
            elif url.path == "/api/ai/config":
                self.send_body(200, pikpak_ai.public_config())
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
            try:
                body = self.read_json()
            except ValueError:
                self.fail(415 if not self.headers.get("Content-Type", "").startswith("application/json") else 400, "请求体不是合法 JSON")
                return
            app = self.app
            if url.path == "/api/trash":
                ids, kind = self.list_field(body, "ids")
                if ids is None or kind not in KINDS:
                    self.fail(400, f"ids 必须是最多 {MAX_IDS} 个字符串的列表，kind 必须是 folder 或 file")
                    return
                if READONLY:
                    self.fail(403, "只读模式：未执行任何删除或改名")
                    return
                started = app.start_trash(kind, ids)
                self.send_body(200 if started else 409, started or {"error": "已有任务在执行，请等它完成"})
            elif url.path == "/api/rename":
                items = body.get("items") if isinstance(body, dict) else None
                if not isinstance(items, list) or len(items) > MAX_IDS or not all(self.valid_rename(i) for i in items) or any(i["kind"] != items[0]["kind"] for i in items):
                    self.fail(400, "items 必须是最多 %d 个 {id, kind, name} 对象，名称不能为空、超过 255 字或含 / \\ : * ? \" < > |" % MAX_IDS)
                    return
                if READONLY:
                    self.fail(403, "只读模式：未执行任何删除或改名")
                    return
                started = app.start_rename(items)
                self.send_body(200 if started else 409, started or {"error": "已有任务在执行，请等它完成"})
            elif url.path == "/api/ai/config":
                if not isinstance(body, dict) or not isinstance(body.get("base_url", ""), str) or not isinstance(body.get("model", ""), str):
                    self.fail(400, "参数不正确")
                    return
                pikpak_ai.save_config(body.get("base_url", ""), body.get("model", ""), body.get("api_key") or "")
                app.ai_results = pikpak_ai.load_results()
                self.send_body(200, pikpak_ai.public_config())
            elif url.path == "/api/ai/test":
                try:
                    self.send_body(200, {"ok": True, "reply": asyncio.run(pikpak_ai.ping(pikpak_ai.load_config()))})
                except pikpak_ai.AIError as e:
                    self.fail(400, str(e))
            elif url.path == "/api/ai/scan":
                if body.get("scope", "level") not in SCOPES:
                    self.fail(400, "scope 必须是 level 或 all")
                    return
                try:
                    started = app.start_ai(str(body.get("parent", "")), body.get("scope", "level"), bool(body.get("force")))
                except pikpak_ai.AIError as e:
                    self.fail(400, str(e))
                    return
                self.send_body(200 if started else 409, started or {"error": "已有任务在执行，请等它完成"})
            elif url.path == "/api/shutdown":
                self.send_body(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self.fail(404, "未知接口")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            self.report(f"POST {url.path}")

    def list_field(self, body, name):
        value = body.get(name) if isinstance(body, dict) else None
        if not isinstance(value, list) or len(value) > MAX_IDS or not all(isinstance(i, str) for i in value):
            return None, None
        return value, body.get("kind")

    def valid_rename(self, item):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or item.get("kind") not in KINDS:
            return False
        name = item.get("name")
        return isinstance(name, str) and 0 < len(name) <= 255 and name == name.strip() and not pikpak_ai.FORBIDDEN.search(name)


def serve(port=8765, open_browser=True):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    app = App()
    index = app.index
    pd.log(
        f"已加载扫描缓存（{app.scanned_at}）：{len(index.folders):,} 个文件夹，"
        f"{index.count.get(ROOT, 0):,} 个文件，共 {pd.human(index.size.get(ROOT, 0))}"
    )
    ads.warm(index)
    info = app.stats()
    pd.log(f"规则分析：疑似广告文件 {info['ad_files']:,} 个；待改名的顶层文件夹 {info['to_rename_folders']:,} 个")
    if app.ai_results:
        pd.log(f"已加载 AI 分析结果 {len(app.ai_results):,} 条")
    top = index.level(ROOT)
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
        pd.log("当前为只读模式（PIKPAK_UI_READONLY=1）：所有删除和改名请求都会被拒绝。")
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
