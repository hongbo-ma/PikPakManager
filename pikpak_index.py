import csv
from collections import defaultdict

from pikpak_dedup import DATA_DIR, FOLDERS_FILE, ROOT, TRASHED_FILE, TRASHED_FOLDERS_FILE, load_jsonl


class Index:
    def __init__(self):
        self.reload()

    def reload(self):
        self.trashed_files = {r["id"] for r in load_jsonl(TRASHED_FILE) if r.get("id")}
        self.trashed_folders = {r["id"] for r in load_jsonl(TRASHED_FOLDERS_FILE) if r.get("id")}
        self.folders = {}
        for f in load_jsonl(FOLDERS_FILE):
            if f.get("id") and f["id"] not in self.trashed_folders:
                self.folders[f["id"]] = {"id": f["id"], "name": f.get("name", ""), "parent_id": f.get("parent_id") or ROOT}
        self.files_by_parent = defaultdict(list)
        self.file_by_id = {}
        for f in load_jsonl(DATA_DIR / "files.jsonl"):
            if not f.get("id") or f["id"] in self.trashed_files or "folder" in (f.get("kind") or ""):
                continue
            self.files_by_parent[f.get("parent_id") or ROOT].append(f)
            self.file_by_id[f["id"]] = f
        self.children = defaultdict(list)
        kids = defaultdict(list)
        for fid, f in self.folders.items():
            kids[f["parent_id"]].append(fid)
        gone, stack = set(), [c for t in self.trashed_folders for c in kids.get(t, ())]
        while stack:
            cur = stack.pop()
            if cur in gone:
                continue
            gone.add(cur)
            stack.extend(kids.get(cur, ()))
        for fid in gone:
            del self.folders[fid]
        for fid, f in self.folders.items():
            self.children[f["parent_id"]].append(fid)
        self.size = {ROOT: 0}
        self.count = {ROOT: 0}
        self.subtree = {ROOT: 0}
        self.depth = {ROOT: 0}
        self._paths = {ROOT: ""}
        stack = [ROOT]
        while stack:
            fid = stack.pop()
            for child in self.children.get(fid, ()):
                self.depth[child] = self.depth[fid] + 1
                stack.append(child)
        for fid in self._postorder():
            own = self.files_by_parent.get(fid, ())
            size = sum(f.get("size", 0) for f in own)
            count = len(own)
            total = 1
            for child in self.children.get(fid, ()):
                size += self.size[child]
                count += self.count[child]
                total += self.subtree[child]
            self.size[fid] = size
            self.count[fid] = count
            self.subtree[fid] = total

    def _postorder(self):
        order, seen, stack = [], set(), [(ROOT, False)]
        while stack:
            fid, done = stack.pop()
            if done:
                order.append(fid)
                continue
            if fid in seen:
                continue
            seen.add(fid)
            stack.append((fid, True))
            for child in self.children.get(fid, ()):
                stack.append((child, False))
        return order

    def ancestors(self, fid):
        out, cur, seen = [], self.folders[fid]["parent_id"], set()
        while cur in self.folders and cur not in seen:
            seen.add(cur)
            out.append(cur)
            cur = self.folders[cur]["parent_id"]
        out.append(ROOT)
        return out

    def path_of(self, fid):
        if fid in self._paths:
            return self._paths[fid]
        chain, cur, seen = [], fid, set()
        while cur not in self._paths and cur in self.folders and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            cur = self.folders[cur]["parent_id"]
        base = self._paths.get(cur, "")
        for node in reversed(chain):
            base = base + "/" + self.folders[node]["name"]
            self._paths[node] = base
        return self._paths.get(fid, "/" + self.folders.get(fid, {}).get("name", ""))

    def info(self, fid):
        f = self.folders[fid]
        return {
            "id": fid,
            "name": f["name"],
            "path": self.path_of(fid),
            "depth": self.depth[fid],
            "size": self.size.get(fid, 0),
            "count": self.count.get(fid, 0),
            "subfolders": len(self.children.get(fid, ())),
            "subtree": self.subtree.get(fid, 0),
        }

    def level(self, parent_id):
        out = [self.info(c) for c in self.children.get(parent_id, ())]
        out.sort(key=lambda x: (-x["size"], x["name"]))
        return out

    def file_info(self, f):
        name = f.get("name", "")
        return {
            "id": f["id"],
            "name": name,
            "parent_id": f.get("parent_id") or ROOT,
            "path": self.path_of(f.get("parent_id") or ROOT) + "/" + name,
            "size": f.get("size", 0),
            "created_time": f.get("created_time", ""),
            "ext": name.rsplit(".", 1)[-1].lower() if "." in name else "",
        }

    def files_level(self, parent_id):
        out = [self.file_info(f) for f in self.files_by_parent.get(parent_id, ())]
        out.sort(key=lambda x: (-x["size"], x["name"]))
        return out

    def _chain(self, parent_id):
        chain, cur, seen = [], parent_id, set()
        while cur not in seen:
            seen.add(cur)
            chain.append(cur)
            if cur == ROOT or cur not in self.folders:
                return chain
            cur = self.folders[cur]["parent_id"]
        return chain

    def direct_summary(self, parent_id):
        own = self.files_by_parent.get(parent_id, ())
        return {"count": len(own), "size": sum(f.get("size", 0) for f in own)}

    def peek(self, fid, limit=12):
        items = [{"name": f.get("name", ""), "size": f.get("size", 0), "kind": "file"} for f in self.files_by_parent.get(fid, ())]
        items += [{"name": self.folders[c]["name"], "size": self.size.get(c, 0), "kind": "folder"} for c in self.children.get(fid, ())]
        items.sort(key=lambda x: -x["size"])
        return items[:limit], len(items)

    def empty_candidates(self):
        out = []
        for fid in self.folders:
            if self.depth.get(fid, 0) < 2 or self.size.get(fid, 0) or self.count.get(fid, 0):
                continue
            parent = self.folders[fid]["parent_id"]
            if parent in self.folders and not self.size[parent] and not self.count[parent]:
                continue
            out.append(fid)
        out.sort(key=lambda f: self.path_of(f))
        return out

    def sorted_folders(self, max_depth=2):
        out = [self.info(f) for f, d in self.depth.items() if f != ROOT and d <= max_depth]
        out.sort(key=lambda x: (-x["size"], x["path"]))
        return out

    def remove_folder(self, fid):
        if fid not in self.folders:
            return
        size, count, total = self.size[fid], self.count[fid], self.subtree[fid]
        for anc in self.ancestors(fid):
            self.size[anc] -= size
            self.count[anc] -= count
            self.subtree[anc] -= total
        self.children[self.folders[fid]["parent_id"]].remove(fid)
        stack = [fid]
        while stack:
            cur = stack.pop()
            stack.extend(self.children.get(cur, ()))
            for f in self.files_by_parent.pop(cur, ()):
                self.file_by_id.pop(f["id"], None)
            self.folders.pop(cur, None)
            self.children.pop(cur, None)
            self.size.pop(cur, None)
            self.count.pop(cur, None)
            self.subtree.pop(cur, None)
            self.depth.pop(cur, None)
            self._paths.pop(cur, None)
        self.trashed_folders.add(fid)

    def remove_file(self, fid):
        f = self.file_by_id.pop(fid, None)
        if f is None:
            return
        for node in self._chain(f.get("parent_id") or ROOT):
            self.size[node] -= f.get("size", 0)
            self.count[node] -= 1
        self.files_by_parent[f.get("parent_id") or ROOT].remove(f)
        self.trashed_files.add(fid)


def write_size_csv(index, path, max_depth=2):
    rows = index.sorted_folders(max_depth)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["排名", "路径", "层级", "大小(字节)", "大小", "文件数", "直接子文件夹数", "上层文件夹"])
        for i, r in enumerate(rows, 1):
            parent = index.folders.get(r["id"], {}).get("parent_id", ROOT)
            w.writerow([i, r["path"], r["depth"], r["size"], human_size(r["size"]), r["count"], r["subfolders"], index.path_of(parent) or "/"])
    return len(rows)


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} B" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
