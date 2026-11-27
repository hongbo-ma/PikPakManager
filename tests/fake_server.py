import argparse
import asyncio
import json
import random
import re
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))

try:
    import pikpak_ai
    import pikpak_dedup as pd
    import pikpak_index as pi
    import pikpak_ui as ui
    from pikpakapi import PikpakException
except ImportError:
    pd = pi = ui = pikpak_ai = None
    PikpakException = Exception

AI_PORT = 8898
AD_IMG_HASH = "ad-image-hash"
AD_VIDEO_HASH = "ad-video-hash"
COUNTS = {}
GB = 1024**3


class FakeClient:
    def __init__(self, live, delay=0.08, rename_mode="as_is"):
        self.live = live
        self.delay = delay
        self.rename_mode = rename_mode
        self.trashed = []
        self.renames = []

    async def offline_file_info(self, fid):
        await asyncio.sleep(self.delay)
        if fid not in self.live:
            raise PikpakException("File or folder is not found")
        return dict(self.live[fid], id=fid, trashed=fid in self.trashed)

    async def delete_to_trash(self, ids):
        await asyncio.sleep(self.delay)
        self.trashed.extend(ids)

    async def file_rename(self, fid, name):
        await asyncio.sleep(self.delay)
        if fid not in self.live:
            raise PikpakException("File or folder is not found")
        self.renames.append((fid, name))
        old = self.live[fid]["name"]
        tail = re.search(r"\.[A-Za-z0-9]{1,5}$", old)
        if self.rename_mode == "dedupe" and self.live[fid]["kind"] == "drive#file" and tail:
            name = f"{name}{tail.group(0)}"
        self.live[fid]["name"] = name
        return {"id": fid, "name": name}


def build_data():
    rng = random.Random(7)
    folders, files, live = [], [], {}

    def add_folder(fid, name, parent_id):
        folders.append({"id": fid, "name": name, "parent_id": parent_id})
        live[fid] = {"name": name, "parent_id": parent_id, "kind": "drive#folder"}

    def add_file(fid, name, parent_id, size, digest=None):
        files.append({"id": fid, "name": name, "parent_id": parent_id, "kind": "drive#file", "size": size, "hash": digest or fid, "created_time": f"2025-{rng.randint(1, 12):02}-{rng.randint(1, 28):02}T10:00:00+08:00"})
        live[fid] = {"name": name, "parent_id": parent_id, "kind": "drive#file"}

    add_folder("P", "My Pack", "")
    for i in range(1, 121):
        add_folder(f"F{i:03}", f"资源 {i:03}", "P")
        for j in range(rng.randint(1, 5)):
            add_file(f"F{i:03}f{j}", f"视频_{i:03}_{j}.mp4", f"F{i:03}", rng.randint(50_000_000, 4 * GB))
    for i in range(121, 131):
        add_folder(f"F{i:03}", f"小目录 {i}", "P")
        add_file(f"F{i:03}f0", "说明.txt", f"F{i:03}", rng.randint(1000, 900_000))
    for i in range(1, 81):
        add_file(f"L{i:03}", f"散文件_{i:03}.{rng.choice(['mp4', 'mkv', 'zip', 'jpg', 'pdf'])}", "P", rng.randint(1_000_000, 6 * GB))
    add_folder("S", "Pack From Shared", "")
    for i in range(5):
        add_folder(f"S{i}", f"分享_{i}", "S")
        add_file(f"S{i}f0", f"分享文件_{i}.mp4", f"S{i}", rng.randint(10_000_000, 900_000_000))
    add_folder("U", "My Upload", "")
    for i in range(6):
        add_file(f"U{i}", f"上传_{i}.mp4", "U", rng.randint(10_000_000, 500_000_000))
    add_folder("MARKER", "[测试数据] 这是假数据", "")
    add_file("MARKERf0", "marker.txt", "MARKER", 1)

    for i in range(1, 7):
        add_file(f"F{i:03}ad", "扫码获取地址.jpg", f"F{i:03}", 300_000, AD_IMG_HASH)
        add_file(f"F{i:03}promo", "某某直播 auu32.com.mp4", f"F{i:03}", 20_000_000, AD_VIDEO_HASH)
    add_folder("ADX", "4096论坛新地址发布器--2025.09.11", "P")
    add_file("ADXf0", "说明.txt", "ADX", 1000)
    for fid, name in (("RN1", "2048.vip-合集 003"), ("RN2", "2048.cc-合集 007"), ("RN3", "2048.cc-合集 010"), ("RN4", "kcf9.com-合集 010")):
        add_folder(fid, name, "P")
        add_file(fid + "f0", "视频.mp4", fid, 1 * GB)
    add_folder("SET", "图集A", "P")
    for j in range(1, 16):
        add_file(f"SET{j:03}", f"2048.cc-IMG_{j:04}.jpg", "SET", 400_000 + j)
    add_file("LX1", "2048.cc-短片_001.mp4", "P", 1200 * 1024 * 1024)
    add_file("LX2", "2048.cc-同名.mp4", "P", 100_000_000)
    add_file("LX3", "kcf9.com-同名.mp4", "P", 100_000_000)
    add_file("LX4", "已存在.mp4", "P", 50_000_000)
    add_file("LX5", "2048.cc-已存在.mp4", "P", 50_000_000)
    add_file("LX6", "官网页面.mhtml", "P", 20_000)
    add_file("LX7", "地址发布器.zip", "P", 2_000_000)
    add_file("LX8", "某站-短片_050.mp4", "P", 300_000_000)
    add_file("LX9", "推广-短片_060.mp4", "P", 300_000_000)
    live["F120"]["name"] = "被改名的目录"
    del live["L080"]
    return folders, files, live


def counts():
    folders, files, _ = build_data()
    return {
        "pack_folders": sum(1 for f in folders if f["parent_id"] == "P"),
        "pack_files": sum(1 for f in files if f["parent_id"] == "P"),
        "set_images": 15,
    }


COUNTS = counts()


def ai_reply(content):
    if "只回复两个字" in content:
        return "正常"
    out = []
    for it in json.loads(content)["items"]:
        name = it["name"]
        if "推广" in name:
            out.append({"i": it["i"], "ad": True, "clean": "", "reason": "推广文件"})
            continue
        m = re.match(r"^(?:[A-Za-z0-9\-]+\.)+(?:cc|com|vip)-", name)
        clean = name[m.end():] if m else (name[len("某站-"):] if name.startswith("某站-") else "")
        out.append({"i": it["i"], "ad": False, "clean": clean, "reason": "AI 测试"})
    return json.dumps({"items": out}, ensure_ascii=False)


class AIHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.headers.get("Authorization") != "Bearer sk-fake-key":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error": "bad key"}')
            return
        reply = ai_reply(body["messages"][-1]["content"])
        data = json.dumps({"choices": [{"message": {"role": "assistant", "content": reply}}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    if ui is None:
        sys.exit("缺少依赖：请用项目的虚拟环境运行，例如  .venv\\Scripts\\python.exe tests\\fake_server.py")
    parser = argparse.ArgumentParser(description="用合成数据和假客户端启动网页工具，用于测试，不会连接 PikPak")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--ai-port", type=int, default=AI_PORT)
    parser.add_argument("--delay", type=float, default=0.08)
    parser.add_argument("--rename-mode", default="as_is", choices=("as_is", "dedupe"))
    args = parser.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="pikpak_fake_"))
    data = tmp / "data"
    data.mkdir()
    for name in ("TRASHED_FILE", "TRASHED_FOLDERS_FILE", "TOKEN_FILE", "RESTORED_FILE", "PLAN_FILE", "CSV_FILE", "RENAMED_FILE"):
        setattr(pd, name, data / (name.lower() + ".jsonl"))
    pd.DATA_DIR = data
    pi.DATA_DIR = data
    pi.FOLDERS_FILE = data / "folders.jsonl"
    pi.TRASHED_FILE = pd.TRASHED_FILE
    pi.TRASHED_FOLDERS_FILE = pd.TRASHED_FOLDERS_FILE
    pi.RENAMED_FILE = pd.RENAMED_FILE
    pikpak_ai.CONFIG_FILE = data / "ai_config.json"
    pikpak_ai.RESULTS_FILE = data / "ai_results.json"
    folders, files, live = build_data()
    for path, records in ((pi.FOLDERS_FILE, folders), (data / "files.jsonl", files)):
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
    client = FakeClient(live, args.delay, args.rename_mode)
    ai = ThreadingHTTPServer(("127.0.0.1", args.ai_port), AIHandler)
    threading.Thread(target=ai.serve_forever, daemon=True).start()

    async def get_client():
        return client

    pd.get_client = get_client
    pd.log(f"测试数据目录：{tmp}（可直接删除）")
    pd.log(f"假 AI 接口：http://127.0.0.1:{args.ai_port}/v1（模型 fake-model，密钥 sk-fake-key）")
    pd.log(f"测试数量：{COUNTS}")
    try:
        ui.serve(port=args.port, open_browser=False)
    finally:
        ai.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
