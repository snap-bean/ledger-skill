"""树状工作账单。目录、状态和正文分别查询，SQLite 负责本地并发与原子提交。"""
import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from ledger import atomic, check_name, digest, encoded, jsonfile, lock, require, uid

VERBS = ("建立", "接入", "迁移", "整合", "查看")
SCHEMA = """
CREATE TABLE nodes(path TEXT PRIMARY KEY, node TEXT UNIQUE, goal TEXT NOT NULL,
 owner TEXT, epoch INTEGER, revision TEXT, entry TEXT, required TEXT);
CREATE TABLE chats(path TEXT REFERENCES nodes, chat TEXT, state TEXT, note TEXT,
 todo TEXT, blocker TEXT, updated TEXT, retired INTEGER, PRIMARY KEY(path,chat));
CREATE TABLE events(seq INTEGER PRIMARY KEY, version TEXT UNIQUE, path TEXT REFERENCES nodes,
 chat TEXT, time TEXT, action TEXT, payload TEXT);
CREATE INDEX events_by_node ON events(path,seq);
CREATE TABLE blobs(hash TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE items(path TEXT REFERENCES nodes, kind TEXT, name TEXT,
 version TEXT REFERENCES events(version), hash TEXT REFERENCES blobs, PRIMARY KEY(path,kind,name));
CREATE TABLE requests(id TEXT PRIMARY KEY, path TEXT REFERENCES nodes, chat TEXT,
 target TEXT REFERENCES nodes, name TEXT, version TEXT, reason TEXT, answer TEXT);
CREATE TABLE tickets(code TEXT PRIMARY KEY, path TEXT REFERENCES nodes, epoch INTEGER,
 owner TEXT, issued TEXT, cursor INTEGER);
"""
STATES = ("已接入", "进行中", "阻塞", "待批", "暂停", "已完成")
SCOPE = "(path=? OR substr(path,1,length(?)+1)=?||'/')"


def now():
    return datetime.now(timezone.utc).isoformat()


def inside(path, parent):
    return path == parent or path.startswith(parent + "/")


def label(path):
    require(isinstance(path, str) and path.strip() == path and path, "请提供有效的项目或节点路径")
    check_name(path)
    require(all(p == p.strip() for p in path.split("/")), "节点名不能以空格开头或结尾")
    return path


def short(s, size=180):
    require(isinstance(s, str) and len(s) <= size, f"摘要最长 {size} 字，正文请作为条目保存")
    return s


def rows(db, sql, params=()):
    return [dict(r) for r in db.execute(sql, params)]


def one(db, sql, *params):
    r = db.execute(sql, params).fetchone()
    return dict(r) if r else None


def node(db, path):
    r = one(db, "SELECT * FROM live_nodes WHERE path=?", path)
    require(r, "节点不存在，请先建立或核对完整路径")
    return r


def cursor(db):
    return db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]


def log(db, path, chat, action, payload):
    v = uid("V")
    db.execute("INSERT INTO events(version,path,chat,time,action,payload) VALUES(?,?,?,?,?,?)",
               (v, path, chat, now(), action, json.dumps(payload, ensure_ascii=False)))
    return v


def add_node(db, path, goal, chat, owner, entry="", required=()):
    require(goal and goal.strip(), "建立节点时请说明目标和完成标准")
    if entry:
        check_name(entry)
    for name in required:
        check_name(name)
    db.execute("INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)",
               (path, uid("N"), short(goal, 500), owner, 1, None, entry, json.dumps(required)))
    v = log(db, path, chat, "建立", dict(goal=goal, entry=entry, required=required))
    db.execute("UPDATE nodes SET revision=? WHERE path=?", (v, path))


def join(db, path, chat):
    n = node(db, path)
    prior = one(db, "SELECT retired FROM chats WHERE path=? AND chat=?", path, chat)
    require(not prior or not prior["retired"], "本会话已移交此节点，请使用新的交接记录接管")
    if not prior:
        db.execute("INSERT INTO chats VALUES(?,?,?,?,?,?,?,0)", (path, chat, STATES[0], "", "", "", now()))
        if n["owner"] is None:
            db.execute("UPDATE nodes SET owner=? WHERE path=?", (chat, path))
        log(db, path, chat, "接入", dict(generation=n["epoch"]))


def access(db, path, chat, manage=False, opening=False):
    bindings = rows(db, "SELECT path,retired FROM chats WHERE chat=? AND state!='待归类'", (chat,))
    if not bindings and opening:
        return
    # 只移交指定节点。独立登记的下级角色继续有效。
    scope = max((b for b in bindings if inside(path,b["path"])),key=lambda b:len(b["path"]),default=None)
    require(scope, "当前对话只可访问已接入的子树。上查须指定条目并获得用户批注")
    require(scope["retired"]!=2,"本对话已停用，需由负责人恢复")
    require(not scope["retired"],"本对话为补充角色，可用 --supplement 提交候选")
    if manage:
        owned = rows(db, "SELECT path FROM nodes WHERE owner=?", (chat,))
        require(any(inside(path,b["path"]) and not any(
                    r["retired"] and inside(r["path"],b["path"]) and inside(path,r["path"]) for r in bindings)
                    for b in owned), "此操作需要该节点或上级负责人")


def change(db, a, chat):
    p = a.path
    n = node(db, p)
    sess = one(db, "SELECT * FROM chats WHERE path=? AND chat=? AND retired=0", p, chat)
    require(a.goal is None or a.goal.strip(), "目标不能为空")
    changes = {k: short(getattr(a, k)) for k in ("state", "note", "todo", "blocker")
               if getattr(a, k) is not None and getattr(a, k) != sess[k]}
    if changes and (a.base is not None or one(db,
            "SELECT 1 FROM events WHERE path=? AND action IN ('回退','恢复节点') LIMIT 1",p)):
        require(a.base == n["revision"], "阶段或内容已有变化，请重新接入后用最新 --base 更新进度")
    items = []
    for kind, specs in (("file", a.file), ("detail", a.detail)):
        for spec in specs:
            name, sep, src = spec.partition("=")
            require(sep and src, "条目应写成 名称=来源文件")
            check_name(name)
            data = Path(src).read_bytes()
            if kind == "detail":
                data.decode("utf-8")
            h = digest(data)
            db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)", (h, data))
            items.append(dict(kind=kind, name=name, hash=h))
    for name in a.drop:
        check_name(name)
        require(one(db, "SELECT 1 FROM items WHERE path=? AND name=? AND kind='file'", p, name),
                "待撤销文件不存在")
        items.append(dict(kind="file", name=name, hash=None))
    require(len({(x["kind"], x["name"]) for x in items}) == len(items), "重复文件或条目")
    if items or a.goal:
        require(a.base == n["revision"], "节点版本已变化或未传 --base，请重新接入核对差异后提交")
        for x in items:
            prior = one(db, "SELECT hash FROM items WHERE path=? AND kind=? AND name=?",
                        p, x["kind"], x["name"])
            if prior and prior["hash"] == x["hash"]:
                x["unchanged"] = True
        items = [x for x in items if not x.get("unchanged")]
        if a.goal:
            access(db, p, chat, manage=True)
            db.execute("UPDATE nodes SET goal=? WHERE path=?", (short(a.goal, 500), p))
    if not changes and not items and not a.goal:
        return
    if changes or items or a.goal:
        sess.update(changes)
        db.execute("UPDATE chats SET state=?,note=?,todo=?,blocker=?,updated=? WHERE path=? AND chat=?",
                   (sess["state"], sess["note"], sess["todo"], sess["blocker"], now(), p, chat))
    v = log(db, p, chat, "进展", dict(changes=changes, items=items, goal=a.goal, basis=a.base))
    if items or a.goal:
        db.execute("UPDATE nodes SET revision=? WHERE path=?", (v, p))
    for x in items:
        db.execute("DELETE FROM items WHERE path=? AND kind=? AND name=?", (p, x["kind"], x["name"]))
        if x["hash"]:
            db.execute("INSERT INTO items VALUES(?,?,?,?,?)", (p, x["kind"], x["name"], v, x["hash"]))


def card(db, p, chat):
    from history import latest
    n = node(db, p)
    recent = rows(db, """SELECT chat,state,note,todo,blocker,updated FROM chats
                      WHERE path=? AND retired=0 ORDER BY (state='已接入' AND note='' AND todo='' AND blocker=''),
                      updated DESC LIMIT 4""", (p,))
    last = one(db, """SELECT version,action,time,payload FROM events WHERE path=?
               AND action IN ('阶段','进展','回退完成','回退','恢复节点','接入旧版','采用') ORDER BY seq DESC LIMIT 1""", p)
    if last:
        body = json.loads(last.pop("payload"))
        if body.get("stage"):
            last["stage"] = body["stage"]
        if body.get("undo"):
            last["undo"] = body["undo"]
        if body.get("items"):
            last["item_count"] = len(body["items"])
    directory = rows(db, "SELECT kind,name FROM items WHERE path=? ORDER BY kind,name LIMIT 9", (p,))
    children = rows(db, """SELECT path FROM live_nodes WHERE substr(path,1,length(?)+1)=?||'/'
                     AND instr(substr(path,length(?)+2),'/')=0
                     AND path NOT IN (SELECT path FROM chats WHERE state='待归类') ORDER BY path LIMIT 9""", (p,p,p))
    return dict(path=p, goal=n["goal"], version=latest(db,p), chat=chat, owner=n["owner"] == chat, base=n["revision"],
                last=last, recent=recent[:3], items=directory[:8], children=[r["path"] for r in children[:8]],
                more=len(directory)>8 or len(children)>8 or len(recent)>3, cursor=cursor(db))


def read_detail(db, p, name, offset):
    data = one(db, """SELECT i.version,b.data FROM items i JOIN blobs b ON i.hash=b.hash
                      WHERE path=? AND name=? AND kind='detail'""", p, name)
    require(data, "未登记该条目")
    txt = data["data"].decode("utf-8")
    return dict(path=p, name=name, version=data["version"], text=txt[offset:offset+2000],
                more=len(txt)>offset+2000)


def ask(db, a, chat):
    target = label(a.parent)
    require(target != a.path and inside(a.path, target), "只能反查本节点的祖先")
    require(a.reason and a.reason.strip(), "请说明所需条目及用途")
    item = one(db, "SELECT version FROM items WHERE path=? AND kind='detail' AND name=?", target, a.request)
    require(item, "所需条目尚未登记")
    rid = uid("R")
    db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?,NULL)",
               (rid, a.path, chat, target, a.request, item["version"], short(a.reason)))
    log(db, a.path, chat, "申请", dict(request=rid))
    return dict(request=rid, state="待用户批注")


def approve(db, a, chat):
    require(a.authorization and a.authorization.strip(), "请记录本次用户明确提出反查或批注的原话")
    r = one(db, "SELECT * FROM requests WHERE id=?", a.approve)
    require(r and not r["answer"] and (r["path"] == a.path or r["target"] == a.path),
            "申请不存在、已处理或节点不符")
    if r["chat"] != chat:
        access(db, r["target"], chat, manage=True)
    db.execute("UPDATE requests SET answer=? WHERE id=?", (short(a.authorization, 500), a.approve))
    log(db, r["path"], chat, "批注", dict(request=a.approve))
    return dict(request=a.approve, state="已批准", version=r["version"])


def view(db, a, chat):
    p = a.path
    from conversations import listing, candidates, profile, jobs
    if a.threads:
        return listing(db,p)
    if a.titles:
        return jobs(db,p,chat)
    if a.candidates:
        return dict(path=p,candidates=candidates(db,p))
    if a.grant:
        r = one(db, "SELECT * FROM requests WHERE id=? AND path=? AND chat=?", a.grant, p, chat)
        require(r and r["answer"], "尚未获批或申请属于其他会话")
        item = read_detail(db, r["target"], r["name"], a.offset)
        require(r["version"] == item["version"], "上级条目已修订，需重新提出申请")
        return item
    if a.detail:
        return read_detail(db, p, a.detail, a.offset)
    if a.version:
        r = one(db, "SELECT * FROM events WHERE version=? AND " + SCOPE, a.version, p,p,p)
        require(r, "当前子树无该版本")
        r["payload"] = json.loads(r["payload"])
        return r
    if a.at:
        from history import preview
        return preview(db,p,a.at)[0]
    if a.history or a.since is not None or a.stages:
        start = a.since or 0
        condition = "path=? AND action='阶段'" if a.stages else SCOPE
        params = (p,) if a.stages else (p,p,p)
        order = "DESC" if a.stages else "ASC"
        events = rows(db, "SELECT seq,version,path,chat,time,action,payload FROM events WHERE " + condition +
                      " AND seq>? ORDER BY seq "+order+" LIMIT 101 OFFSET ?", (*params,start,a.offset))
        for e in events:
            body = json.loads(e.pop("payload"))
            for k in ("changes","stage","target","undo","affected","goal","role","topic","proposal","previous","epoch"):
                if body.get(k):
                    e[k] = body[k]
            if body.get("items"):
                e["items"] = [{"name":x["name"],"kind":x["kind"],"removed":not x["hash"]} for x in body["items"]]
        return dict(events=events[:100], cursor=events[99]["seq"] if len(events)>100 else cursor(db),
                    more=len(events)>100)
    if a.items:
        return dict(path=p, items=rows(db, "SELECT * FROM items WHERE path=? ORDER BY kind,name LIMIT 50 OFFSET ?",
                                      (p, a.offset)))
    n = node(db, p)
    nodes = rows(db, "SELECT path,goal,owner,epoch,revision FROM live_nodes WHERE " + SCOPE + " ORDER BY path", (p,p,p))
    chats = rows(db, "SELECT * FROM chats WHERE path IN (SELECT path FROM live_nodes) AND " + SCOPE + " AND retired=0 ORDER BY path,updated", (p,p,p))
    requests = rows(db, "SELECT * FROM requests WHERE path IN (SELECT path FROM live_nodes) AND " + SCOPE + " AND answer IS NULL", (p,p,p))
    archived = {r["path"] for r in chats if r["state"]=="待归类"}
    chats = [r for r in chats if r["path"] not in archived]
    for r in chats:
        info = profile(db,r["path"],r["chat"])
        r.update(role=info["role"],title=info["title"])
    return dict(path=p, node=n["node"], nodes=[r for r in nodes if r["path"] not in archived],
                chats=chats, pending=requests, candidate_count=len(candidates(db,p)),cursor=cursor(db))


def migrate(db, p):
    n = node(db, p)
    code = "H" + uid("")[0:16]
    db.execute("DELETE FROM tickets WHERE path=?", (p,))
    db.execute("INSERT INTO tickets VALUES(?,?,?,?,?,?)", (code, p, n["epoch"], n["owner"], now(), cursor(db)))
    log(db, p, n["owner"], "准备移交", dict(epoch=n["epoch"]))
    return dict(path=p, handoff=code, prompt=f"接入 {p} {code}", active_until_taken=True)


def transfer(db, p, chat, code=None):
    n = node(db, p)
    if code:
        ticket = one(db, "SELECT * FROM tickets WHERE path=? AND code=?", p, code)
        require(ticket and ticket["epoch"] == n["epoch"] and ticket["owner"] == n["owner"],
                "交接记录无效、已失效或已接管")
        require(n["owner"] != chat, "请在新对话中接管")
    require(not one(db,"SELECT 1 FROM chats WHERE path=? AND chat=? AND retired=2",p,chat),
            "该对话已停用，需先由负责人恢复")
    previous = one(db, "SELECT * FROM chats WHERE path=? AND chat=?", p, n["owner"])
    db.execute("UPDATE chats SET retired=1 WHERE path=? AND chat=?", (p, n["owner"]))
    db.execute("DELETE FROM tickets WHERE path=?", (p,))
    db.execute("UPDATE nodes SET owner=?,epoch=epoch+1 WHERE path=?", (chat, p))
    db.execute("UPDATE chats SET retired=0 WHERE path=? AND chat=?", (p, chat))
    join(db, p, chat)
    if previous:
        db.execute("UPDATE chats SET state=?,note=?,todo=?,blocker=?,updated=? WHERE chat=? AND path=?",
                   (previous["state"], previous["note"], previous["todo"], previous["blocker"], now(), chat, p))
    if n["owner"] and n["owner"] != chat:
        db.execute("UPDATE requests SET chat=? WHERE path=? AND chat=? AND answer IS NULL",
                   (chat,p,n["owner"]))
    log(db, p, chat, "接管", dict(previous=n["owner"], epoch=n["epoch"]+1))


def cli():
    parser = argparse.ArgumentParser(description="项目账单 2.0 · 输入动作和项目/模块路径")
    parser.add_argument("--home", type=Path, default=Path(os.environ.get("LEDGER_HOME", "~/.ledger")))
    parser.add_argument("--root", type=Path, help="指定新账本目录或显式定位已有账本")
    parser.add_argument("--source", default=os.environ.get("CODEX_THREAD_ID"), help="宿主的稳定会话标识")
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in VERBS:
        c = sub.add_parser(verb)
        c.add_argument("path", nargs="?" if verb=="查看" else None, help="项目/模块/子模块")
        if verb in ("建立","接入"):
            c.add_argument("--topic", help="对话任务短名")
        if verb=="建立":
            c.add_argument("--goal", required=True)
            c.add_argument("--entry")
            c.add_argument("--require", action="append", default=[])
        elif verb=="接入":
            c.add_argument("ticket", nargs="?")
            mode = c.add_mutually_exclusive_group()
            mode.add_argument("--stage", help="给本节点及其当前子树命名一个阶段")
            mode.add_argument("--rollback", help="回退到本节点阶段名或历史版本")
            mode.add_argument("--accept",help="采用补充成果版本")
            mode.add_argument("--reject",help="退回补充成果版本")
            mode.add_argument("--supplement",action="store_true",help="以补充对话提交候选")
            mode.add_argument("--confirm-title",help="回填宿主已核实的标题")
            c.add_argument("--original-title",help="同步前的宿主标题")
            c.add_argument("--target",help="已登记的对话编号")
            c.add_argument("--role",choices=("协","补","停"))
            c.add_argument("--auto-title",choices=("on","off"))
            c.add_argument("--expect", help="查看 --at 返回的预览标识")
            c.add_argument("--legacy", type=Path, help="从旧账本目录读取并建立独立的树状副本")
            c.add_argument("--state", choices=STATES)
            for name in ("note","todo","blocker","base","goal","request","parent","reason","approve","authorization"):
                c.add_argument("--"+name)
            for name in ("file","drop","detail"):
                c.add_argument("--"+name, action="append", default=[])
        elif verb=="查看":
            modes = c.add_mutually_exclusive_group()
            c.add_argument("--at",help="按阶段名或版本预览回退，可配合 --detail 或 --file 定向取回")
            for name in ("detail","version","grant"):
                modes.add_argument("--"+name)
            modes.add_argument("--since",type=int)
            c.add_argument("--proposal",help="按候选版本查看 --detail 或取回 --file")
            modes.add_argument("--file")
            modes.add_argument("--archive")
            c.add_argument("--save-as", type=Path)
            for name in ("items","history","stages","threads","titles","candidates"):
                modes.add_argument("--"+name, action="store_true")
            c.add_argument("--offset",type=int,default=0)
        elif verb=="迁移":
            method = c.add_mutually_exclusive_group()
            method.add_argument("--remote",type=Path,help="异地交接包的新路径，省略时为本机交接")
            method.add_argument("--recover",type=int,help="旧对话无法打开时，在新会话指定查看到的负责人代次")
            c.add_argument("--authorization",help="用户本次明确指定接管目标的原话")
        elif verb=="整合":
            c.add_argument("--at",help="只读整合旧阶段或版本")
            c.add_argument("--out",type=Path)
            c.add_argument("--entry")
            c.add_argument("--pick",action="append",default=[])
    return parser


def connect(root, create=False):
    file = root/"ledger.sqlite3"
    require(create or file.is_file(), "未找到 2.0 账本，请核对目录。旧账本请用兼容工具读取")
    db = sqlite3.connect(file, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    if create:
        db.executescript(SCHEMA)
    db.execute("""CREATE TEMP VIEW live_nodes AS SELECT n.* FROM nodes n LEFT JOIN events e
                  ON e.version=n.revision WHERE e.action IS NULL OR e.action!='封存'""")
    return db


def initialize(root, path, a, chat, imported, legacy):
    import project_io
    require(not root.exists(), "账本目标必须是新目录，已有数据不会被覆盖")
    root.parent.mkdir(exist_ok=True, parents=True)
    project = imported[0]["project"] if imported else legacy[0]["project"] if legacy else uid("P")
    with TemporaryDirectory(dir=root.parent) as folder:
        stage = Path(folder)/"book"
        stage.mkdir()
        with closing(connect(stage, create=True)) as db, db:
            if imported:
                project_io.restore(db, imported, chat)
            elif legacy:
                from legacy_import import copy_heads
                copy_heads(db, legacy, path, chat)
            else:
                add_node(db,path,a.goal,chat,chat,a.entry or "",a.require)
                join(db,path,chat)
            from conversations import enrich, edit
            if a.topic is not None:
                edit(db,path,chat,a)
            result = enrich(db,path,chat,a.source,card(db,path,chat))
            root_id = node(db,path)["node"]
            db.execute("CREATE TABLE identity(project TEXT, root TEXT, node TEXT)")
            db.execute("INSERT INTO identity VALUES(?,?,?)", (project,path,root_id))
        atomic(stage/"INDEX.json", encoded(dict(format=3, root=path, project=project, node=root_id, database="ledger.sqlite3")))
        stage.rename(root)
    return project, dict(result, directory=str(root), project=project)


def registry(home):
    f = home/"registry.json"
    return jsonfile(f) if f.is_file() else {}


def dispatch(db, a, chat, project, root):
    from project_io import package, integrate
    from conversations import archive_binding, bind, confirm, decide, edit, enrich, legacy_path, propose, review
    p = a.path
    if a.verb=="建立":
        require(a.topic is None,"建立子节点不会接入对话，请在接入时指定主题")
        parent = p.rpartition("/")[0]
        require(parent, "项目已经存在，请用接入")
        access(db,parent,chat,manage=True)
        node(db,parent)
        require(not legacy_path(db,parent),"历史资料下面不能建立工作节点")
        require(not one(db,"SELECT 1 FROM nodes WHERE path=?",p), "节点已存在或已封存，请接入或从上级恢复")
        add_node(db,p,a.goal,chat,None,a.entry or "",a.require)
        return dict(path=p, node=node(db,p)["node"], prompt="接入 "+p)
    if a.verb!="查看" and not getattr(a,"confirm_title",None):
        require(not legacy_path(db,p),"这是旧版历史资料，请选定实际工作节点")
    if a.verb=="接入":
        from history import stage, rollback
        progress = any(x is not None for x in (a.state,a.note,a.todo,a.blocker,a.goal)) or any(
            (a.file,a.detail,a.drop,a.request,a.approve))
        editing = bool(a.role or a.auto_title or a.topic is not None)
        prior = one(db,"SELECT * FROM chats WHERE path=? AND chat=?",p,chat)
        require(not a.expect or a.rollback, "--expect 只配合 --rollback")
        require(a.original_title is None or a.confirm_title,"原始标题只用于回执")
        require(not a.target or editing or a.confirm_title,"请指定角色或标题操作")
        if a.confirm_title is not None:
            require(not (editing or progress or a.ticket or a.base),"回执需独立记录")
            return confirm(db,p,chat,a.target or chat,a.confirm_title,a.original_title)
        if a.accept is not None or a.reject is not None:
            require(not (editing or progress or a.ticket),"请单独处理一个候选")
            return decide(db,p,chat,a)
        historical = not a.ticket and archive_binding(db,a.source)
        if historical and not (a.role or a.target or a.auto_title) and (not prior or prior["retired"]==1):
            require(a.stage is None and a.rollback is None,"历史补充对话不能更改阶段")
            a.supplement = True
        if a.supplement:
            require(not (a.ticket or a.target or a.role or a.auto_title or a.goal is not None),
                    "补充对话不能接管或调整角色")
            if prior:
                require(prior["retired"]==1,"仅补充对话可用，停用的对话须先恢复")
            else:
                access(db,p,chat,opening=True)
                n = node(db,p)
                require(n["owner"] or historical,"请先由主力接入工作节点")
                db.execute("INSERT INTO chats VALUES(?,?,?,?,?,?,?,1)",(p,chat,STATES[0],"","","",now()))
                log(db,p,chat,"接入",dict(generation=n["epoch"],role="补"))
            if a.topic is not None:
                edit(db,p,chat,a)
            result = propose(db,p,chat,a)
            return enrich(db,p,chat,a.source,dict(card(db,p,chat),**result))
        if a.role or a.target or a.auto_title:
            require(not (a.ticket or progress or a.base or a.stage is not None or a.rollback is not None),
                    "请单独维护对话")
            if prior:
                bind(db,p,chat,a.source)
            return edit(db,p,chat,a)
        require(not (editing and (a.stage is not None or a.rollback is not None or a.request or a.approve)),
                "请将命名与阶段、申请或批注分开")
        previous = None
        if a.rollback is not None or a.stage is not None:
            require(not (progress or a.ticket or a.base),
                    "请分开执行阶段操作和普通进展")
            access(db,p,chat)
            node(db,p)
            if a.stage is not None:
                return dict(path=p,stage=a.stage.strip(),version=stage(db,p,chat,a.stage))
            return rollback(db,p,chat,a.rollback,a.expect,a.authorization)
        if a.ticket:
            require(not progress,
                    "请先接管，核对当前目录后再提交进展")
            previous = node(db,p)["owner"]
            transfer(db,p,chat,a.ticket)
        else:
            access(db,p,chat,opening=True)
            join(db,p,chat)
        if a.request or a.approve:
            require(not (a.request and a.approve), "申请和批注需分别记录")
            require(not any((a.file,a.drop,a.detail,a.goal,a.state,a.note,a.todo,a.blocker,a.ticket)),
                    "请将反查申请或批注与进展分开保存")
            result = ask(db,a,chat) if a.request else approve(db,a,chat)
            return enrich(db,p,chat,a.source,result)
        if a.topic is not None:
            edit(db,p,chat,a)
        change(db,a,chat)
        return enrich(db,p,chat,a.source,card(db,p,chat),[previous])
    if a.verb=="迁移" and a.recover is not None:
        require(a.authorization and a.authorization.strip(), "需要用户本次明确指定迁移至本会话")
        require(not archive_binding(db,a.source) and not one(db,"SELECT 1 FROM chats WHERE chat=?",chat),
                "应急接管仅供尚未接入此项目的新会话使用")
        n = node(db,p)
        require(n["owner"] and n["epoch"]==a.recover, "负责人已变化或尚未指定，先查看节点")
        transfer(db,p,chat)
        log(db,p,chat,"应急移交",dict(authorization=short(a.authorization,500)))
        return enrich(db,p,chat,a.source,card(db,p,chat),[n["owner"]])
    if a.verb!="查看" or not one(db,"SELECT 1 FROM chats WHERE path=? AND chat=? AND retired!=0",p,chat):
        access(db,p,chat,manage=a.verb=="迁移",opening=a.verb=="查看")
    node(db,p)
    if a.verb=="查看":
        require(a.offset>=0 and (a.since is None or 0<=a.since<=cursor(db)), "分页位置或游标无效")
        historic = None
        if a.proposal is not None:
            require(not a.at and (a.detail or a.file),"请指出要审核的候选正文或文件")
            historic = review(db,p,a.proposal,a.detail or a.file,"detail" if a.detail else "file")
            if a.detail:
                from project_io import file_bytes
                text = file_bytes(db,historic["hash"]).decode("utf-8")
                return dict(path=p,name=a.detail,proposal=a.proposal,text=text[a.offset:a.offset+2000],
                            more=len(text)>a.offset+2000)
        if a.at:
            require(not (a.threads or a.titles or a.candidates or a.grant or a.version or a.stages or a.history or a.items or a.since is not None),
                    "历史定位只可搭配正文或取回文件")
            if a.file or a.archive or a.detail:
                from history import replay
                from project_io import file_bytes
                _, snapshot = replay(db,p,a.at)
                kind = "archive" if a.archive else "file" if a.file else "detail"
                historic = snapshot[p]["items"].get((kind, a.archive or a.file or a.detail))
                require(historic, "该节点在指定阶段没有此条目")
                if a.detail:
                    text = file_bytes(db,historic["hash"]).decode("utf-8")
                    return dict(path=p,name=a.detail,version=historic["version"],
                                text=text[a.offset:a.offset+2000],more=len(text)>a.offset+2000)
        if a.file or a.archive:
            from project_io import file_bytes
            require(a.save_as, "取回文件需用 --save-as 指定新的目标文件")
            dest = a.save_as.expanduser().resolve()
            require(root != dest and root not in dest.parents, "请将文件保存到账本以外")
            kind = "archive" if a.archive else "file"
            row = historic or one(db,"SELECT hash FROM items WHERE path=? AND kind=? AND name=?",p,kind,a.archive or a.file)
            require(row, "没有该文件")
            data = file_bytes(db,row["hash"])
            with dest.open("xb") as f:
                f.write(data)
            return dict(saved=str(dest),hash=row["hash"])
        return view(db,a,chat)
    if a.verb=="迁移" and not a.remote:
        return migrate(db,p)
    out = a.remote if a.verb=="迁移" else a.out or root.parent/(p.replace("/","-")+"-成品-"+uid("")[:8])
    out = out.expanduser().resolve()
    require(root!=out and root not in out.parents, "请选择账本目录以外的位置")
    if a.verb=="迁移":
        return package(db,p,project,out)
    return integrate(db,p,out,a.entry,a.pick,a.at)


def main():
    from project_io import unpack
    a = cli().parse_args()
    home = a.home.expanduser().resolve()
    records = registry(home)
    if a.verb=="查看" and not a.path:
        return dict(projects=sorted(records))
    require(a.source and a.source.strip(), "需要稳定的 --source 会话标识")
    chat = "C"+digest(a.source.encode())[:32]
    imported = legacy = None
    if a.verb=="接入" and (a.legacy or (a.path.lower().endswith(".zip") and Path(a.path).is_file())):
        require(not any((a.ticket,a.note,a.state,a.todo,a.blocker,a.goal,a.file,a.drop,a.detail,a.request,a.approve,a.stage,a.rollback,
                         a.expect,a.role,a.target,a.auto_title,a.confirm_title,a.original_title,a.accept,a.reject,a.supplement)),
                "导入迁移包与进展请分开执行")
        if a.legacy:
            from legacy_import import read_old
            require("/" not in a.path, "请为旧项目指定一个根标签")
            legacy = read_old(a.legacy)
        else:
            imported = unpack(Path(a.path))
            a.path = imported[0]["root"]
    p = label(a.path)
    existing = [k for k in records if inside(p,k)]
    key = max(existing, key=len) if existing else None
    fresh = imported is not None or legacy is not None or (a.verb=="建立" and "/" not in p)
    if fresh:
        root = (a.root or Path(p.replace("/","-")+".ledger")).expanduser().resolve()
        with lock(home):
            records = registry(home)
            require(not any(inside(p,k) or inside(k,p) for k in records), "本机已登记重叠路径，请核对项目或指定独立 --home")
            if legacy:
                old = a.legacy.resolve()
                require(root != old and old not in root.parents, "请在旧账本之外建立新副本")
            project, result = initialize(root,p,a,chat,imported,legacy)
            records[p] = dict(project=project,directory=str(root))
            try:
                atomic(home/"registry.json", encoded(records))
            except OSError:
                result["warning"] = "账本已保存，注册失败。请使用 --root 指向已保存的目录"
            return result
    require(a.root or key, "未登记该路径，请先建立或接入迁移包")
    root = (a.root or Path(records[key]["directory"])).expanduser().resolve()
    index = jsonfile(root/"INDEX.json")
    require(index["format"] in (2,3) and inside(p,index["root"]), "账本路径与节点不符")
    if index["format"]==2:
        require(a.verb=="查看" or (a.verb=="迁移" and a.remote) or a.verb=="整合",
                "rc1 账本只读。请由原负责人迁移为 ZIP，在独立 --home 和新目录接入")
    if key:
        require(records[key]["project"]==index["project"] and Path(records[key]["directory"])==root,
                "同名项目已绑定其他账本，请核对 --home 与 --root")
    readonly = a.verb in ("查看","整合") or (a.verb=="迁移" and a.remote)
    with closing(connect(root)) as db, db:
        db.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
        bound = one(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='identity'")
        if index["format"]==3 or bound or "node" in index:
            expected = dict(project=index["project"],root=index["root"],node=index.get("node"))
            require(bound and one(db,"SELECT * FROM identity")==expected and
                    node(db,index["root"])["node"]==expected["node"], "项目索引与数据库身份不符，已停止操作")
        return dispatch(db,a,chat,index["project"],root)


def execute():
    import zipfile
    try:
        print(json.dumps(main(),ensure_ascii=False,separators=(",",":")))
    except (sqlite3.Error, KeyError, ValueError, OSError, AttributeError, TypeError, RuntimeError,
            zipfile.BadZipFile) as exc:
        sys.exit("账单操作未完成："+str(exc))
