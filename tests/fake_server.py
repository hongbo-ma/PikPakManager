import argparse
import asyncio
import json
import random
import shutil
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))

import pikpak_dedup as pd
import pikpak_index as pi
import pikpak_ui as ui
from pikpakapi import PikpakException


class FakeClient:
    def __init__(self, live, delay=0.08):
        self.live = live
        self.delay = delay
        self.trashed = []

    async def offline_file_info(self, fid):
        await asyncio.sleep(self.delay)
        if fid not in self.live:
            raise PikpakException("File or folder is not found")
        return dict(self.live[fid], id=fid, trashed=fid in self.trashed)

    async def delete_to_trash(self, ids):
        await asyncio.sleep(self.delay)
        self.trashed.extend(ids)


def build_data():
    rng = random.Random(7)
    folders, files, live = [], [], {}

    def add_folder(fid, name, parent_id):
        folders.append({"id": fid, "name": name, "parent_id": parent_id})
        live[fid] = {"name": name, "parent_id": parent_id, "kind": "drive#folder"}

    def add_file(fid, name, parent_id, size):
        files.append({"id": fid, "name": name, "parent_id": parent_id, "kind": "drive#file", "size": size, "hash": fid, "created_time": f"2025-{rng.randint(1, 12):02}-{rng.randint(1, 28):02}T10:00:00+08:00"})
        live[fid] = {"name": name, "parent_id": parent_id, "kind": "drive#file"}

    add_folder("P", "My Pack", "")
    for i in range(1, 121):
        add_folder(f"F{i:03}", f"资源 {i:03}", "P")
        for j in range(rng.randint(1, 5)):
            add_file(f"F{i:03}f{j}", f"视频_{i:03}_{j}.mp4", f"F{i:03}", rng.randint(50_000_000, 4_000_000_000))
    for i in range(121, 131):
        add_folder(f"F{i:03}", f"小目录 {i}", "P")
        add_file(f"F{i:03}f0", f"说明.txt", f"F{i:03}", rng.randint(1000, 900_000))
    for i in range(1, 81):
        add_file(f"L{i:03}", f"散文件_{i:03}.{rng.choice(['mp4', 'mkv', 'zip', 'jpg', 'pdf'])}", "P", rng.randint(1_000_000, 6_000_000_000))
    add_folder("S", "Pack From Shared", "")
    for i in range(5):
        add_folder(f"S{i}", f"分享_{i}", "S")
        add_file(f"S{i}f0", f"分享文件_{i}.mp4", f"S{i}", rng.randint(10_000_000, 900_000_000))
    add_folder("U", "My Upload", "")
    for i in range(6):
        add_file(f"U{i}", f"上传_{i}.mp4", "U", rng.randint(10_000_000, 500_000_000))
    add_folder("MARKER", "[测试数据] 这是假数据", "")
    add_file("MARKERf0", "marker.txt", "MARKER", 1)
    live["F120"]["name"] = "被改名的目录"
    del live["L080"]
    return folders, files, live


def main():
    parser = argparse.ArgumentParser(description="用合成数据和假客户端启动网页工具，用于测试，不会连接 PikPak")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--delay", type=float, default=0.08)
    args = parser.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="pikpak_fake_"))
    data = tmp / "data"
    data.mkdir()
    for name in ("TRASHED_FILE", "TRASHED_FOLDERS_FILE", "TOKEN_FILE", "RESTORED_FILE", "PLAN_FILE", "CSV_FILE"):
        setattr(pd, name, data / (name.lower() + ".jsonl"))
    pd.DATA_DIR = data
    pi.DATA_DIR = data
    pi.FOLDERS_FILE = data / "folders.jsonl"
    pi.TRASHED_FILE = pd.TRASHED_FILE
    pi.TRASHED_FOLDERS_FILE = pd.TRASHED_FOLDERS_FILE
    folders, files, live = build_data()
    for path, records in ((pi.FOLDERS_FILE, folders), (data / "files.jsonl", files)):
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
    client = FakeClient(live, args.delay)

    async def get_client():
        return client

    pd.get_client = get_client
    pd.log(f"测试数据目录：{tmp}（可直接删除）")
    try:
        ui.serve(port=args.port, open_browser=False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
