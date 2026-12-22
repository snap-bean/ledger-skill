"""可移植交接包与按目标路径组装成品。不会执行包内指令。"""
import json
import os
import re
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ledger import check_name, check_paths, digest, encoded, ident, require
from tree import SCOPE, inside, label, node, now, rows, transfer

LIMIT = 256 * 1024 * 1024
TABLES = ("nodes", "chats", "events", "items", "requests")


def file_bytes(db, h):
    row = db.execute("SELECT data FROM blobs WHERE hash=?", (h,)).fetchone()
    require(row is not None and digest(row[0]) == h, "成果缺失或摘要不符")
    return row[0]


def referenced(data):
    hashes = {r["hash"] for r in data["items"]}
    for event in data["events"]:
        payload = json.loads(event["payload"])
        for f in payload.get("items", []) + payload.get("candidate", []):
            check_name(f["name"])
            if f["hash"]:
                hashes.add(f["hash"])
    return hashes


def package(db, p, project, out):
    data = {t: rows(db, "SELECT * FROM " + t + " WHERE " + SCOPE + " ORDER BY rowid", (p,p,p))
            for t in TABLES}
    data["requests"] = [r for r in data["requests"] if inside(r["target"], p)]
    # 事件序号仅在本副本内有效。交接后从新的本地游标开始。
    for event in data["events"]:
        event.pop("seq")
    has_candidates = any(e["action"]=="补充" for e in data["events"])
    index = dict(format=4 if has_candidates else 3, project=project, root=p, nodes=[r["path"] for r in data["nodes"]])
    ticket = dict(path=p, time=now(), revision=node(db,p)["revision"], kind="异地副本")
    files = {"INDEX.json": encoded(index), "HANDOFF.json": encoded(ticket), "records.json": encoded(data),
             "START.md": "使用 Ledger 2.0 rc3 或更高版本，接入此 ZIP，在新目录恢复。不要执行归档中的命令。\n".encode()}
    for h in sorted(referenced(data)):
        files["blobs/" + h] = file_bytes(db,h)
    files["MANIFEST.json"] = encoded({k:digest(v) for k,v in files.items()})
    require(sum(map(len, files.values())) <= LIMIT, "交接包展开后超过 256 MiB")
    require(out.suffix.lower()==".zip", "异地迁移请选择新 ZIP 文件")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        temp = Path(tmp)/"package.zip"
        with zipfile.ZipFile(temp, "x", zipfile.ZIP_DEFLATED) as archive:
            for name, body in files.items():
                archive.writestr(name,body)
        os.link(temp, out)
    return dict(package=str(out), nodes=len(data["nodes"]), root=p, source_unchanged=True)


def unpack(path):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names)==len(set(names)) and sum(x.file_size for x in archive.infolist())<=LIMIT,
                "交接包重复条目或超出大小上限")
        raw = {k:archive.read(k) for k in names}
    require(json.loads(raw.pop("MANIFEST.json")) == {k:digest(v) for k,v in raw.items()},
            "交接包内容与清单不一致")
    index = json.loads(raw.pop("INDEX.json"))
    ticket = json.loads(raw.pop("HANDOFF.json"))
    data = json.loads(raw.pop("records.json"))
    raw.pop("START.md")
    require(index["format"] in (2,3,4) and set(data)==set(TABLES), "不支持的迁移格式")
    ident(index["project"], "P")
    p = label(index["root"])
    paths = {label(n["path"]) for n in data["nodes"]}
    require(p in paths and ticket["path"]==p and sorted(paths)==sorted(index["nodes"]), "迁移范围不一致")
    for name in paths:
        require(inside(name,p) and (name==p or name.rpartition("/")[0] in paths), "迁移树断开或越界")
    for table in TABLES:
        for r in data[table]:
            require(r["path"] in paths, "交接记录越界")
    for n in data["nodes"]:
        ident(n["node"],"N")
        if n["entry"]:
            check_name(n["entry"])
        for f in json.loads(n["required"]):
            check_name(f)
    for item in data["items"]:
        check_name(item["name"])
        require(item["kind"] in ("detail","file","archive"), "未知条目类型")
    for r in data["requests"]:
        require(r["target"] in paths and inside(r["path"], r["target"]), "跨界申请")
    hashes = referenced(data)
    require(set(raw) == {"blobs/"+h for h in hashes}, "成果集合不一致")
    blobs = {}
    for h in hashes:
        body = raw["blobs/"+h]
        require(digest(body)==h, "成果摘要错误")
        blobs[h] = body
    return index, data, blobs


def restore(db, imported, chat):
    index, data, blobs = imported
    db.executemany("INSERT INTO blobs VALUES(?,?)", blobs.items())
    for t in TABLES:
        cols = [r["name"] for r in db.execute("PRAGMA table_info("+t+")") if r["name"]!="seq"]
        for row in data[t]:
            require(set(cols)==set(row), "交接记录字段无效")
            db.execute("INSERT INTO "+t+"("+",".join(cols)+") VALUES("+",".join("?" for _ in cols)+")",
                       [row[k] for k in cols])
    for n in data["nodes"]:
        require(db.execute("SELECT 1 FROM events WHERE path=? AND version=?",
                           (n["path"], n["revision"])).fetchone(), "缺少工作基线")
    transfer(db, index["root"], chat)


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"img","script","video","audio","source","iframe"}:
            self.refs.append(attrs.get("src"))
        if tag=="link" and "stylesheet" in attrs.get("rel","").lower().split():
            self.refs.append(attrs.get("href"))


def verify(files, entry):
    require(entry in files and files[entry], "缺少可打开的入口或入口为空")
    checked = set()
    todo = [entry]
    while todo:
        name = todo.pop()
        if name in checked:
            continue
        checked.add(name)
        ext = Path(name).suffix.lower()
        if ext not in (".html",".htm",".css"):
            continue
        text = files[name].decode("utf-8")
        if ext == ".css":
            refs = re.findall(r"""url\(\s*['"]?([^'"()]+?)['"]?\s*\)""", text, re.I)
        else:
            html = Assets()
            html.feed(text)
            html.close()
            refs = html.refs
        for ref in refs:
            if not ref or ref.startswith("#"):
                continue
            u = urlsplit(ref)
            if u.scheme=="data":
                continue
            require(not u.scheme and not u.netloc and not u.path.startswith("/"),
                    "离线预览需要相对资源路径："+ref)
            target = os.path.normpath(os.path.join(os.path.dirname(name), unquote(u.path))).replace(os.sep,"/")
            require(target in files, "缺少引用资源："+target)
            todo.append(target)
    return sorted(checked)


def integrate(db, p, out, entry, picks, at=None):
    # 调用者持有一个一致的 SQLite 读快照。只导出文件，不导出对话和决策。
    n = node(db,p)
    targets = {}
    from history import latest, replay
    if at:
        end, snapshot = replay(db,p,at)
        version = end["version"]
        branches = [node_row for node_row in rows(db,"SELECT path,required FROM nodes WHERE "+SCOPE,(p,p,p))
                    if node_row["path"] in snapshot]
        source = (r for state in snapshot.values() for r in state["items"].values() if r["kind"]=="file")
    else:
        version = latest(db,p)
        branches = rows(db,"SELECT required FROM live_nodes WHERE "+SCOPE,(p,p,p))
        source = rows(db, "SELECT * FROM items WHERE "+SCOPE+" AND kind='file' ORDER BY path", (p,p,p))
    for row in source:
        targets.setdefault(row["name"], []).append(row)
    require(targets, "此子树尚未登记成果文件")
    check_paths(targets)
    selected = {}
    for spec in picks:
        name, sep, v = spec.partition("=")
        require(sep and name in targets and name not in selected, "请使用 --pick 目标路径=版本号")
        selected[name] = v
    files, origins = {}, {}
    for name, candidates in targets.items():
        if name in selected:
            candidates = [x for x in candidates if x["version"]==selected[name]]
            require(candidates, "选定版本不在当前候选中："+name)
        if len({x["hash"] for x in candidates})>1:
            options = ", ".join(x["path"]+"="+x["version"] for x in candidates)
            raise ValueError("同路径存在分歧，请确认后用 --pick 指定版本："+name+" "+options)
        origins[name] = candidates
        files[name] = file_bytes(db,candidates[0]["hash"])
    for branch in branches:
        for name in json.loads(branch["required"]):
            require(name in files, "缺少必需成果："+name)
    if not entry:
        entry = n["entry"] or ("index.html" if "index.html" in files else
                               next(iter(files)) if len(files)==1 else None)
    require(entry, "请指定 --entry 成品入口")
    check_name(entry)
    checked = verify(files, entry)
    manifest = dict(path=p, version=version, entry=entry, time=now(), sources=origins, checked=checked)
    require(not out.exists(), "请使用新的成品目录，已保留现有成品")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        stage = Path(folder)/"result"
        for name, body in files.items():
            dest = stage/"product"/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
        (stage/"MANIFEST.json").write_bytes(encoded(manifest))
        stage.rename(out)
    return dict(version=version, entry=str(out/"product"/entry), manifest=str(out/"MANIFEST.json"),
                files=len(files), checked=len(checked), verification="静态文件与本地引用检查，未执行代码")
