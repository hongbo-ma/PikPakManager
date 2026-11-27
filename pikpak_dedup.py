import argparse
import asyncio
import csv
import getpass
import hashlib
import inspect
import json
import os
import re
import sys
import time
from collections import Counter, deque
from datetime import datetime
from pathlib import Path

import httpx
from pikpakapi import PikPakApi, PikpakException

DATA_DIR = Path(__file__).resolve().parent / "data"
TOKEN_FILE = DATA_DIR / "token.json"
FILES_FILE = DATA_DIR / "files.jsonl"
FOLDERS_FILE = DATA_DIR / "folders.jsonl"
DONE_FILE = DATA_DIR / "done_folders.jsonl"
STATE_FILE = DATA_DIR / "scan_state.json"
PLAN_FILE = DATA_DIR / "plan.json"
CSV_FILE = DATA_DIR / "duplicates.csv"
TRASHED_FILE = DATA_DIR / "trashed.jsonl"
TRASHED_FOLDERS_FILE = DATA_DIR / "trashed_folders.jsonl"
RESTORED_FILE = DATA_DIR / "restored.jsonl"
RENAMED_FILE = DATA_DIR / "renamed.jsonl"
ROOT = ""
PAGE_SIZE = 100
BATCH = 100
BATCH_DELAY = 0.3
FILES_URL = f"https://{PikPakApi.PIKPAK_API_HOST}/drive/v1/files"
UNTRASHED_ONLY = json.dumps({"trashed": {"eq": False}})
MAX_LIVE_FOLDERS = 2000
NON_RETRYABLE = ("invalid", "not found", "not allowed", "filters")
HTTP_ARGS = {"timeout": 30}
FATAL_HINTS = ("token", "username or password", "unauthor", "login")


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if n < 1024 or unit == "PB":
            return f"{int(n)} B" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def fmt_duration(seconds):
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}小时{m:02d}分"
    if m:
        return f"{m}分{s:02d}秒"
    return f"{s}秒"


def layer_estimate(parents, enqueued, queue):
    depth_cache = {ROOT: 0}

    def depth_of(fid):
        chain, cur = [], fid
        while cur not in depth_cache and cur in parents:
            chain.append(cur)
            cur = parents[cur] or ROOT
        base = depth_cache.get(cur, 0)
        for i, c in enumerate(reversed(chain), 1):
            depth_cache[c] = base + i
        return depth_cache.get(fid, 0)

    discovered = Counter(depth_of(i) for i in enqueued)
    pending = Counter(depth_of(i) for i in queue)
    if not pending:
        return None
    depth = min(pending)
    processed = discovered[depth] - pending[depth]
    ratio = discovered[depth + 1] / processed if processed > 0 else 0.0
    return {
        "depth": depth,
        "processed": processed,
        "discovered": discovered[depth],
        "ratio": ratio,
        "remaining": len(queue) + ratio * pending[depth],
    }


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def load_jsonl(path):
    if not path.exists():
        return []
    out = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def append_jsonl(path, records):
    with path.open("a", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def load_ids(path):
    return {r["id"] for r in load_jsonl(path) if r.get("id")}


def save_json(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def read_csv_rows(path):
    p = Path(path)
    for enc in ("utf-8-sig", "gbk"):
        try:
            with p.open("r", encoding=enc, newline="") as fh:
                return list(csv.DictReader(fh))
        except UnicodeDecodeError:
            continue
    sys.exit(f"无法读取 CSV: {path}")


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]


class AuthError(Exception):
    pass


def save_token(client):
    DATA_DIR.mkdir(exist_ok=True)
    save_json(
        TOKEN_FILE,
        {
            "encoded_token": client.encoded_token,
            "device_id": client.device_id,
            "user_id": client.user_id,
            "saved_at": now_iso(),
        },
    )


async def on_token_refresh(client, **_):
    save_token(client)


def build_client(email=None, password=None):
    DATA_DIR.mkdir(exist_ok=True)
    saved = {}
    if TOKEN_FILE.exists():
        saved = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    kwargs = {
        "httpx_client_args": HTTP_ARGS,
        "token_refresh_callback": on_token_refresh,
    }
    if saved.get("encoded_token"):
        return PikPakApi(encoded_token=saved["encoded_token"], device_id=saved.get("device_id"), **kwargs)
    if email and password:
        return PikPakApi(
            username=email,
            password=password,
            device_id=hashlib.md5(f"{email}{password}".encode()).hexdigest(),
            **kwargs,
        )
    raise AuthError("未登录：请先运行  python pikpak_dedup.py login")


async def get_client():
    client = build_client(
        os.environ.get("PIKPAK_EMAIL"),
        os.environ.get("PIKPAK_PASSWORD"),
    )
    if not client.access_token:
        try:
            await client.login()
        except (PikpakException, httpx.HTTPError) as e:
            if TOKEN_FILE.exists():
                TOKEN_FILE.unlink()
            raise AuthError(f"登录失败：{e}") from None
        save_token(client)
    return client


async def api(client, fn, *args, retries=8, backoff=2.0, **kwargs):
    delay = backoff
    for attempt in range(1, retries + 1):
        try:
            return await fn(*args, **kwargs)
        except PikpakException as e:
            msg = str(e)
            if any(h in msg.lower() for h in FATAL_HINTS):
                if TOKEN_FILE.exists():
                    TOKEN_FILE.unlink()
                raise AuthError(f"PikPak 鉴权失败：{msg}\n请重新登录：python pikpak_dedup.py login") from None
            if attempt == retries or any(h in msg.lower() for h in NON_RETRYABLE):
                raise
            log(f"API 报错（第 {attempt}/{retries} 次），{delay:.0f}s 后重试：{msg}")
        except httpx.HTTPError as e:
            if attempt == retries:
                raise
            log(f"网络错误（第 {attempt}/{retries} 次），{delay:.0f}s 后重试：{e}")
        await asyncio.sleep(delay)
        delay = min(delay * 2, 120)


async def show_quota(client):
    try:
        quota = (await api(client, client.get_quota_info)).get("quota", {})
    except Exception as e:
        log(f"配额查询失败：{e}")
        return 0, 0, 0
    limit = int(quota.get("limit") or 0)
    usage = int(quota.get("usage") or 0)
    trash = int(quota.get("usage_in_trash") or 0)
    log(f"空间：已用 {human(usage)} / 总量 {human(limit)}，回收站占用 {human(trash)}")
    return limit, usage, trash


async def cmd_login(args):
    email = os.environ.get("PIKPAK_EMAIL") or input("PikPak 账号（邮箱 / 手机号）：").strip()
    password = os.environ.get("PIKPAK_PASSWORD") or getpass.getpass("密码：")
    if not email or not password:
        sys.exit("账号和密码不能为空")
    if TOKEN_FILE.exists():
        TOKEN_FILE.unlink()
    client = build_client(email, password)
    try:
        await client.login()
    except (PikpakException, httpx.HTTPError) as e:
        sys.exit(f"登录失败：{e}")
    save_token(client)
    log("登录成功，已保存会话（data/token.json），之后无需再输入密码")
    await show_quota(client)


async def list_folder(client, folder_id, delay):
    files, subfolders, nbytes = [], [], 0
    token = None
    while True:
        data = await api(
            client,
            client.file_list,
            size=PAGE_SIZE,
            parent_id=folder_id or None,
            next_page_token=token,
        )
        for item in data.get("files", []):
            if not item.get("id"):
                continue
            if "folder" in (item.get("kind") or ""):
                subfolders.append(
                    {"id": item["id"], "name": item.get("name", ""), "parent_id": folder_id}
                )
                continue
            size = int(item.get("size") or 0)
            files.append(
                {
                    "id": item["id"],
                    "name": item.get("name", ""),
                    "parent_id": folder_id,
                    "kind": item.get("kind", ""),
                    "size": size,
                    "hash": item.get("hash") or "",
                    "created_time": item.get("created_time", ""),
                }
            )
            nbytes += size
        token = data.get("next_page_token")
        if not token:
            break
        if delay:
            await asyncio.sleep(delay)
    return files, subfolders, nbytes


def cached_totals():
    files = {f["id"]: f for f in load_jsonl(FILES_FILE) if f.get("id")}
    folders = {f["id"] for f in load_jsonl(FOLDERS_FILE) if f.get("id")}
    return files, folders


async def cmd_scan(args):
    if args.fresh:
        for p in (FILES_FILE, FOLDERS_FILE, DONE_FILE, STATE_FILE):
            p.unlink(missing_ok=True)
        log("已清空旧扫描缓存")
    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    done = load_ids(DONE_FILE)
    queue = deque(fid for fid in state.get("queue", []) if fid not in done)
    if not state.get("started"):
        queue.append(ROOT)
    parents = {f["id"]: f.get("parent_id") or ROOT for f in load_jsonl(FOLDERS_FILE) if f.get("id")}
    queued = set(queue)
    lost = [i for i in parents if i not in done and i not in queued]
    if lost:
        log(f"自检：{len(lost)} 个已发现但不在待处理队列里的文件夹，已加回队列")
        queue.extend(lost)
        queued.update(lost)
    enqueued = set(queue) | done
    base_files, _ = cached_totals()
    base_count = len(base_files)
    base_bytes = sum(f.get("size", 0) for f in base_files.values())
    client = await get_client()
    _, usage, _ = await show_quota(client)
    log(
        f"开始扫描（请求间隔 {args.delay}s）：已完成 {len(done)} 个文件夹，待处理 {len(queue)} 个"
    )
    log("  说明：子文件夹在扫描过程中逐步发现，百分比和预计剩余时间按目录层级估算并不断修正；按 Ctrl+C 可随时中断，重新运行即续扫。")
    t0 = time.time()
    last_print = 0.0
    done0 = len(done)
    n_files = n_bytes = 0
    while queue:
        fid = queue.popleft()
        if fid in done:
            continue
        try:
            files, subfolders, nbytes = await list_folder(client, fid, args.delay)
        except KeyboardInterrupt:
            save_json(STATE_FILE, {"started": True, "queue": [fid] + list(queue)})
            log("已中断，进度已保存。重新运行 scan 可继续。")
            sys.exit(130)
        except Exception as e:
            save_json(STATE_FILE, {"started": True, "queue": [fid] + list(queue)})
            log(f"扫描出错，已保存进度，出错的文件夹 id={fid!r}：{e}")
            log("稍后重新运行  python pikpak_dedup.py scan  即可从此处继续。")
            sys.exit(1)
        append_jsonl(FILES_FILE, files)
        append_jsonl(FOLDERS_FILE, subfolders)
        for sf in subfolders:
            parents[sf["id"]] = fid
            if sf["id"] not in enqueued and sf["id"] not in done:
                enqueued.add(sf["id"])
                queue.append(sf["id"])
        save_json(STATE_FILE, {"started": True, "queue": list(queue) + [fid]})
        append_jsonl(DONE_FILE, [{"id": fid}])
        done.add(fid)
        n_files += len(files)
        n_bytes += nbytes
        elapsed = time.time() - t0
        if args.verbose or not queue or elapsed - last_print >= 10:
            last_print = elapsed
            processed = len(done) - done0
            proc_rate = processed / elapsed * 60 if elapsed > 0 else 0.0
            est = layer_estimate(parents, enqueued, queue)
            remaining = est["remaining"] if est else 0.0
            total_est = len(done) + remaining
            layer_text = f" | 第{est['depth']}层 {est['processed']}/{est['discovered']:,}" if est else ""
            if not remaining:
                eta_text = "0秒"
            elif proc_rate > 0:
                eta_text = f"约{fmt_duration(remaining / proc_rate * 60)}"
            else:
                eta_text = "计算中"
            total_bytes = base_bytes + n_bytes
            gauge = f"，约占已用空间 {min(100, total_bytes / usage * 100):.0f}%" if usage else ""
            log(
                f"进度 约{len(done) / total_est * 100:.1f}% | 文件夹 {len(done):,}，待处理 {len(queue):,}{layer_text} | "
                f"速率 {proc_rate:.0f} 个/分钟 | 已用时 {fmt_duration(elapsed)} | 预计剩余 {eta_text} | "
                f"文件 {base_count + n_files:,}（{human(total_bytes)}{gauge}）"
            )
        if args.delay:
            await asyncio.sleep(args.delay)
        if args.max_seconds and time.time() - t0 >= args.max_seconds:
            log(
                f"已达到本次运行时长上限（{fmt_duration(args.max_seconds)}），进度已保存。"
                "重新运行  python pikpak_dedup.py scan  可继续。"
            )
            return
    files, folders = cached_totals()
    log(
        f"扫描完成（本次用时 {fmt_duration(time.time() - t0)}）：文件夹 {len(folders)} 个，"
        f"文件 {len(files)} 个，共 {human(sum(f.get('size', 0) for f in files.values()))}"
    )
    log("下一步：python pikpak_dedup.py report  （纯本地分析，几秒内完成）")


def created_key(f):
    try:
        return (0, datetime.fromisoformat(f["created_time"].replace("Z", "+00:00")).timestamp())
    except (ValueError, KeyError, TypeError, AttributeError):
        return (1, 0.0)


def build_paths(files, folders):
    cache = {ROOT: ""}

    def folder_path(fid):
        if fid in cache:
            return cache[fid]
        parts, cur, seen = [], fid, set()
        while cur and cur not in cache and cur in folders and cur not in seen:
            seen.add(cur)
            parts.append(folders[cur].get("name", ""))
            cur = folders[cur].get("parent_id") or ROOT
        base = cache.get(cur, "")
        path = base + ("/" + "/".join(reversed(parts)) if parts else "")
        cache[fid] = path
        return path

    for f in files.values():
        f["path"] = folder_path(f.get("parent_id") or ROOT) + "/" + f.get("name", "")


def cmd_report(args):
    if not FILES_FILE.exists():
        sys.exit("没有扫描数据，请先运行  python pikpak_dedup.py scan")
    t0 = time.time()
    log("读取扫描缓存...")
    files, _ = cached_totals()
    folders = {f["id"]: f for f in load_jsonl(FOLDERS_FILE) if f.get("id")}
    log(f"共 {len(files):,} 个文件、{len(folders):,} 个文件夹，正在还原完整路径...")
    build_paths(files, folders)
    log("按 hash + 大小分组中...")
    groups, no_hash, empty = {}, [], []
    for f in files.values():
        if "folder" in (f.get("kind") or ""):
            continue
        if not f.get("hash"):
            no_hash.append(f)
            continue
        if f.get("size", 0) <= 0:
            empty.append(f)
            continue
        if f["size"] < args.min_size:
            continue
        groups.setdefault((f["hash"], f["size"]), []).append(f)
    dup_groups = []
    for (h, size), items in groups.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (created_key(x), len(x["path"]), x["path"], x["id"]))
        keeper = items[0]
        dup_groups.append(
            {
                "hash": h,
                "size": size,
                "keeper_id": keeper["id"],
                "keeper_path": keeper["path"],
                "dups": [
                    {
                        "id": d["id"],
                        "path": d["path"],
                        "created_time": d.get("created_time", ""),
                        "same_folder": d.get("parent_id") == keeper.get("parent_id"),
                    }
                    for d in items[1:]
                ],
            }
        )
    dup_groups.sort(key=lambda g: (-g["size"] * len(g["dups"]), g["keeper_path"]))
    dup_count = sum(len(g["dups"]) for g in dup_groups)
    reclaim = sum(g["size"] * len(g["dups"]) for g in dup_groups)
    same_folder = sum(1 for g in dup_groups for d in g["dups"] if d["same_folder"])
    plan = {
        "created_at": now_iso(),
        "min_size": args.min_size,
        "total_files": len(files),
        "total_bytes": sum(f.get("size", 0) for f in files.values()),
        "group_count": len(dup_groups),
        "dup_count": dup_count,
        "reclaim_bytes": reclaim,
        "groups": dup_groups,
    }
    DATA_DIR.mkdir(exist_ok=True)
    log(f"发现 {len(dup_groups):,} 个重复组、{dup_count:,} 个重复文件，正在写入清单...")
    PLAN_FILE.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    with CSV_FILE.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["group", "status", "id", "path", "size_bytes", "size", "hash", "created_time", "same_folder_as_keeper"])
        for i, g in enumerate(dup_groups, 1):
            k = files[g["keeper_id"]]
            w.writerow([i, "KEEP", k["id"], k["path"], g["size"], human(g["size"]), g["hash"], k.get("created_time", ""), ""])
            for d in g["dups"]:
                w.writerow([i, "DUP", d["id"], d["path"], g["size"], human(g["size"]), g["hash"], d["created_time"], "Y" if d["same_folder"] else "N"])

    total_bytes = plan["total_bytes"]
    log(f"扫描缓存：文件 {len(files)} 个，共 {human(total_bytes)}")
    if not dup_groups:
        log("未发现内容重复的文件。")
        return
    log(f"发现重复组 {len(dup_groups)} 个，重复文件 {dup_count} 个，可释放 {human(reclaim)}")
    log(f"  其中同一文件夹内的重复 {same_folder} 个（通常是复制产生的副本），跨文件夹的重复 {dup_count - same_folder} 个（请人工判断是否为有意保留）")
    log(f"  无 hash 无法判断的文件 {len(no_hash)} 个；0 字节文件 {len(empty)} 个（未参与去重）")
    log(f"  小于 1MB 的重复文件 {sum(1 for g in dup_groups if g['size'] < 1024 * 1024 for _ in g['dups'])} 个（如各文件夹里的 readme/封面，建议保留）")
    log("")
    log("浪费空间最多的 15 组：")
    log(f"  {'可释放':>10}  {'重复数':>4}  保留的文件")
    for g in dup_groups[:15]:
        log(f"  {human(g['size'] * len(g['dups'])):>10}  {len(g['dups']):>4}  {g['keeper_path']}")
    log("")
    log(f"完整清单：{CSV_FILE}")
    log(f"机器可读计划：{PLAN_FILE}")
    log("确认无误后执行：python pikpak_dedup.py trash --yes   （仅移入回收站，可 restore 恢复）")


async def cmd_trash(args):
    if not PLAN_FILE.exists():
        sys.exit("没有去重计划，请先运行  python pikpak_dedup.py report")
    plan = json.loads(PLAN_FILE.read_text(encoding="utf-8"))
    dup_path = {d["id"]: d["path"] for g in plan["groups"] for d in g["dups"]}
    dup_size = {d["id"]: g["size"] for g in plan["groups"] for d in g["dups"]}
    if args.csv:
        rows = read_csv_rows(args.csv)
        ids = [r["id"] for r in rows if (r.get("status") or "").upper() == "DUP" and r.get("id") in dup_path]
    else:
        ids = list(dup_path)
    if args.min_size:
        ids = [i for i in ids if dup_size.get(i, 0) >= args.min_size]
    ids = list(dict.fromkeys(ids))
    if not ids:
        log("没有需要处理的文件。")
        return
    already = load_ids(TRASHED_FILE)
    ids = [i for i in ids if i not in already]
    if not ids:
        log("计划中的文件都已处理过。")
        return
    total = sum(dup_size.get(i, 0) for i in ids)
    log(f"即将把 {len(ids)} 个文件（{human(total)}）移入 PikPak 回收站。按大小预览前 8 个：")
    for i in sorted(ids, key=lambda i: -dup_size.get(i, 0))[:8]:
        log(f"  {human(dup_size.get(i, 0)):>10}  {dup_path.get(i, i)}")
    if len(ids) > 8:
        log(f"  ... 共 {len(ids)} 个，完整清单见 {CSV_FILE.name}")
    if args.dry_run:
        log("预览模式：未做任何更改。")
        return
    if not args.yes:
        try:
            answer = input("确认移入回收站？输入 yes 继续：").strip().lower()
        except EOFError:
            answer = ""
        if answer != "yes":
            sys.exit("未确认，已取消（没有做任何更改）。确认执行请加 --yes")
    client = await get_client()
    t0 = time.time()
    ok = failed = 0
    for batch in chunks(ids, BATCH):
        try:
            await api(client, client.delete_to_trash, batch, retries=2, backoff=1.0)
            succeeded = list(batch)
        except Exception as e:
            log(f"批量操作失败，改为逐个处理：{e}")
            succeeded = []
            for i in batch:
                try:
                    await api(client, client.delete_to_trash, [i], retries=3)
                    succeeded.append(i)
                except Exception as e2:
                    log(f"  失败 {i}：{e2}")
        append_jsonl(
            TRASHED_FILE,
            [{"id": i, "path": dup_path.get(i, ""), "size": dup_size.get(i, 0), "time": now_iso()} for i in succeeded],
        )
        ok += len(succeeded)
        failed += len(batch) - len(succeeded)
        handled = ok + failed
        elapsed = time.time() - t0
        eta = (len(ids) - handled) / handled * elapsed if handled else 0.0
        log(
            f"进度 {handled}/{len(ids)}（{handled / len(ids) * 100:.1f}%）| 成功 {ok}  失败 {failed} | "
            f"已用时 {fmt_duration(elapsed)} | 预计剩余 约{fmt_duration(eta)}"
        )
        await asyncio.sleep(BATCH_DELAY)
    log(f"完成：已移入回收站 {ok} 个，失败 {failed} 个。")
    log("请到 PikPak 回收站核对，空间要在清空回收站后才会释放。误删可用  python pikpak_dedup.py restore  恢复。")
    await show_quota(client)


async def cmd_restore(args):
    if not TRASHED_FILE.exists() and not TRASHED_FOLDERS_FILE.exists():
        sys.exit("没有操作记录，无需恢复")
    restored = load_ids(RESTORED_FILE)
    ids = [r["id"] for r in load_jsonl(TRASHED_FOLDERS_FILE) if r.get("id") and r["id"] not in restored]
    ids += [r["id"] for r in load_jsonl(TRASHED_FILE) if r.get("id") and r["id"] not in restored]
    ids = list(dict.fromkeys(ids))
    if not ids:
        log("所有由本工具移入回收站的内容都已恢复过了。")
        return
    log(f"将从回收站恢复 {len(ids)} 项（先文件夹，后文件）...")
    client = await get_client()
    t0 = time.time()
    ok = failed = 0
    for batch in chunks(ids, BATCH):
        try:
            await api(client, client.untrash, batch, retries=2, backoff=1.0)
            succeeded = list(batch)
        except Exception as e:
            log(f"批量恢复失败，改为逐个处理：{e}")
            succeeded = []
            for i in batch:
                try:
                    await api(client, client.untrash, [i], retries=3)
                    succeeded.append(i)
                except Exception as e2:
                    log(f"  失败 {i}：{e2}")
        append_jsonl(RESTORED_FILE, [{"id": i, "time": now_iso()} for i in succeeded])
        ok += len(succeeded)
        failed += len(batch) - len(succeeded)
        handled = ok + failed
        elapsed = time.time() - t0
        eta = (len(ids) - handled) / handled * elapsed if handled else 0.0
        log(f"进度 {handled}/{len(ids)}（{handled / len(ids) * 100:.1f}%）| 已恢复 {ok}  失败 {failed} | 预计剩余 约{fmt_duration(eta)}")
        await asyncio.sleep(BATCH_DELAY)
    log(f"完成：已恢复 {ok} 个，失败 {failed} 个。")


async def list_untrashed(client, folder_id):
    items, token = [], None
    while True:
        data = await api(
            client,
            client._request_get,
            FILES_URL,
            {"parent_id": folder_id, "limit": PAGE_SIZE, "filters": UNTRASHED_ONLY, "page_token": token},
        )
        items.extend(data.get("files", []))
        token = data.get("next_page_token")
        if not token:
            return items


async def verify_empty_live(client, folder_id):
    stack, checked, files = [folder_id], 0, []
    while stack:
        fid = stack.pop()
        checked += 1
        if checked > MAX_LIVE_FOLDERS:
            return False, "线上文件夹结构远大于缓存，已跳过", checked
        for item in await list_untrashed(client, fid):
            if "folder" in (item.get("kind") or ""):
                stack.append(item["id"])
            else:
                files.append(item.get("name", ""))
        if files:
            return False, f"线上有文件：{files[0]}", checked
    return True, "", checked


async def cmd_clean_empty(args):
    from pikpak_index import Index

    if not FOLDERS_FILE.exists():
        sys.exit("没有扫描数据，请先运行  python pikpak_dedup.py scan")
    index = Index()
    cands = index.empty_candidates()
    total_sub = sum(index.subtree[c] for c in cands)
    log(
        f"缓存中共 {len(index.folders):,} 个文件夹；完全为空的文件夹树 {len(cands)} 棵"
        f"（含子文件夹共 {total_sub} 个，不含顶层的 3 个容器目录）"
    )
    for fid in cands[:15]:
        log("  " + index.path_of(fid))
    if len(cands) > 15:
        log(f"  ... 共 {len(cands)} 个")
    if args.dry_run:
        log("预览模式：未做任何更改。")
        return
    if not cands:
        return
    client = await get_client()
    log("开始逐个线上核验并清理：每个文件夹都会实时确认内部没有任何文件（含下载中的）后才移入回收站...")
    t0 = time.time()
    last_print = 0.0
    removed = skipped = 0
    skipped_list = []
    for i, fid in enumerate(cands, 1):
        try:
            ok, reason, _ = await verify_empty_live(client, fid)
            if ok:
                await api(client, client.delete_to_trash, [fid])
        except Exception as e:
            ok, reason = False, f"核验或操作失败：{e}"
        if ok:
            append_jsonl(
                TRASHED_FOLDERS_FILE,
                [{"id": fid, "path": index.path_of(fid), "subtree": index.subtree[fid], "time": now_iso()}],
            )
            removed += 1
        else:
            skipped += 1
            skipped_list.append((index.path_of(fid), reason))
        elapsed = time.time() - t0
        if elapsed - last_print >= 5 or i == len(cands):
            last_print = elapsed
            eta = elapsed / i * (len(cands) - i)
            log(
                f"进度 {i}/{len(cands)}（{i / len(cands) * 100:.1f}%）| 已清理 {removed} | 跳过 {skipped} | "
                f"已用时 {fmt_duration(elapsed)} | 预计剩余 约{fmt_duration(eta)}"
            )
        await asyncio.sleep(0.2)
    log(f"完成：已移入回收站 {removed} 棵空文件夹树，跳过 {skipped} 个。")
    for path, reason in skipped_list[:20]:
        log(f"  跳过 {path}：{reason}")
    if len(skipped_list) > 20:
        log(f"  ... 共跳过 {len(skipped_list)} 个")
    log("请到 PikPak 回收站核对。恢复：python pikpak_dedup.py restore")


def cmd_export(args):
    from pikpak_index import Index, write_size_csv

    if not FOLDERS_FILE.exists():
        sys.exit("没有扫描数据，请先运行  python pikpak_dedup.py scan")
    index = Index()
    out = DATA_DIR / "folders_by_size.csv"
    n = write_size_csv(index, out, args.depth)
    log(f"已导出 {n:,} 个文件夹（第 1 到第 {args.depth} 层），按大小从大到小：{out}")


def cmd_ui(args):
    from pikpak_ui import serve

    serve(port=args.port, open_browser=not args.no_browser)


async def cmd_info(args):
    client = await get_client()
    await show_quota(client)
    if FILES_FILE.exists():
        files, folders = cached_totals()
        state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
        done_ids = load_ids(DONE_FILE)
        queue = [f for f in state.get("queue", []) if f not in done_ids]
        parents = {f["id"]: f.get("parent_id") or ROOT for f in load_jsonl(FOLDERS_FILE) if f.get("id")}
        est = layer_estimate(parents, set(parents) | done_ids | set(queue), queue)
        if queue and est:
            total_est = len(done_ids) + est["remaining"]
            log(
                f"扫描进度：约{len(done_ids) / total_est * 100:.1f}%（第{est['depth']}层 {est['processed']}/{est['discovered']:,}，"
                f"待处理约 {est['remaining']:.0f} 个文件夹，含尚未发现的）"
            )
        else:
            log(f"扫描状态：已完成（{len(folders):,} 个文件夹）")
        log(f"扫描缓存：文件 {len(files):,} 个（{human(sum(f.get('size', 0) for f in files.values()))}）")
    else:
        log("尚未扫描：python pikpak_dedup.py scan")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="pikpak_dedup",
        description="PikPak 网盘文件去重工具（按文件 hash + 大小判定内容完全相同）",
        epilog=(
            "流程：login 登录 → scan 全量扫描（只读，可中断续扫）→ report 生成重复清单 → "
            "人工核对 duplicates.csv → trash 移入回收站（可 restore 恢复）\n"
            "账号可通过环境变量 PIKPAK_EMAIL / PIKPAK_PASSWORD 提供，登录后会话保存在 data/token.json。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("login", help="登录并保存会话")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("scan", help="递归扫描全部文件（只读）")
    p.add_argument("--fresh", action="store_true", help="清空旧缓存重新扫描")
    p.add_argument("--delay", type=float, default=0.25, help="每次请求后的间隔秒数，被限流时可调大（默认 0.25）")
    p.add_argument("--max-seconds", type=int, default=0, help="本次最多运行多少秒，到时优雅停止并保存进度（默认 0，不限制）")
    p.add_argument("-v", "--verbose", action="store_true", help="每个文件夹都打印进度")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("report", help="分析扫描结果，生成 duplicates.csv 和 plan.json")
    p.add_argument("--min-size", type=parse_size, default=0, help="忽略小于该大小的文件（默认 0，可用如 10MB）")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("trash", help="按计划把重复文件移入回收站")
    p.add_argument("--csv", help="按编辑过的 CSV 执行，只处理 status=DUP 的行")
    p.add_argument("--min-size", type=parse_size, default=0, help="只处理不小于该大小的文件（默认 0，可用如 1MB）")
    p.add_argument("--dry-run", action="store_true", help="只预览将处理的文件，不执行")
    p.add_argument("--yes", action="store_true", help="跳过确认")
    p.set_defaults(func=cmd_trash)

    p = sub.add_parser("restore", help="把本工具移入回收站的文件和文件夹全部恢复")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("clean-empty", help="清理完全为空的文件夹（逐个线上核验后移入回收站）")
    p.add_argument("--dry-run", action="store_true", help="只列出空文件夹，不执行")
    p.set_defaults(func=cmd_clean_empty)

    p = sub.add_parser("export", help="按文件夹大小从大到小导出 CSV")
    p.add_argument("--depth", type=int, default=2, help="导出到第几层（默认 2）")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("ui", help="打开本地网页工具：点选/拖拽框选文件夹后批量移入回收站")
    p.add_argument("--port", type=int, default=8765, help="本地端口（默认 8765，被占用时自动往后找）")
    p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("info", help="查看空间用量和扫描进度")
    p.set_defaults(func=cmd_info)
    return parser


def parse_size(text):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?I?B?)\s*", str(text).upper())
    if not m:
        raise argparse.ArgumentTypeError(f"无法识别的大小 {text!r}（示例：10MB、1.5GB）")
    mult = {"": 1, "B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}[m.group(2)[:1]]
    return int(float(m.group(1)) * mult)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = build_parser()
    args = parser.parse_args()
    try:
        if inspect.iscoroutinefunction(args.func):
            asyncio.run(args.func(args))
        else:
            args.func(args)
    except AuthError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
