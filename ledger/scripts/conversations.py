"""角色与命名。真实宿主定位和改名回执只保存在当前副本。"""
import json
import re
from pathlib import Path

from ledger import check_name, digest, require
from tree import SCOPE, access, log, node, one, short


def thread_id(source):
    match = re.fullmatch(r"(?:codex://threads/)?([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})", source)
    return match.group(1) if match else None


def archive_binding(db,source):
    """只信任本机核实过的宿主绑定。旧版对话编号不一定由当前标识派生。"""
    tid = thread_id(source)
    if not tid or not one(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_titles'"):
        return None
    return one(db,"""SELECT t.* FROM local_titles t JOIN chats c USING(path,chat)
                    WHERE t.thread_id=? AND c.state='待归类' ORDER BY t.manual,t.path LIMIT 1""",tid)


def bind(db, path, chat, source, *, legacy=False):
    tid = thread_id(source)
    if not tid:
        return
    require(legacy or "C"+digest(source.encode())[:32]==chat, "会话标识不匹配")
    db.execute("""CREATE TABLE IF NOT EXISTS local_titles(
        path TEXT,chat TEXT,thread_id TEXT NOT NULL,original TEXT,applied TEXT,manual INTEGER DEFAULT 0,
        alias TEXT NOT NULL DEFAULT '', PRIMARY KEY(path,chat),
        FOREIGN KEY(path,chat) REFERENCES chats(path,chat))""")
    # 一个宿主侧栏只有一个标题。已有绑定时不让另一节点在进度更新时覆盖它。
    archive = None if legacy else archive_binding(db,source)
    if archive and not local(db,path,chat):
        # 用户已选定实际模块，沿用原来的手动标题保护或把同步位置转到该模块。
        db.execute("UPDATE local_titles SET manual=1 WHERE path=? AND chat=?",
                   (archive["path"],archive["chat"]))
        db.execute("""INSERT INTO local_titles(path,chat,thread_id,original,applied,manual,alias)
                      VALUES(?,?,?,?,?,?,?)""",(path,chat,tid,archive["original"],archive["applied"],
                                             archive["manual"],archive["alias"]))
    else:
        bound = one(db,"SELECT 1 FROM local_titles WHERE thread_id=? AND manual=0",tid)
        db.execute("INSERT OR IGNORE INTO local_titles(path,chat,thread_id,manual) VALUES(?,?,?,?)",
                   (path,chat,tid,int(bool(bound))))
    require(local(db,path,chat)["thread_id"]==tid, "宿主对话与已登记记录不同")


def local(db,p,c):
    if not one(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_titles'"):
        return {}
    return one(db,"SELECT * FROM local_titles WHERE path=? AND chat=?",p,c) or {}


def legacy_path(db,p):
    return bool(one(db,"SELECT 1 FROM events WHERE path=? AND action='接入旧版' AND path LIKE '%/C%'",p)
                and re.fullmatch(r".+/C[0-9a-f]{32}(?:-V[0-9a-f]{32})?",p))


def title(path, role, generation, topic):
    name = f"【L{path.count('/')+1}·{role}·{generation:02d}】"
    topic = " ".join(topic.split())
    width = max(16, 75-len(name)-min(len(topic),28))
    if len(path)>width:
        path = path[:width//2-1]+"…"+path[-width//2:]
    return name+path+("｜"+topic[:32] if topic else "")


def profile(db,p,c):
    n = node(db,p)
    row = one(db,"SELECT * FROM chats WHERE path=? AND chat=?",p,c)
    require(row, "该节点未登记此对话")
    hist = legacy_path(db,p) and row["state"]=="待归类"
    role = "主" if c==n["owner"] else "停" if row["retired"]==2 else "补" if hist or row["retired"] else "协"
    epoch = n["epoch"]
    predecessor = successor = None
    topic = ""
    chain = []
    for e in db.execute("""SELECT chat,action,payload,version FROM events
                           WHERE path=? AND action IN ('接管','命名','接入') ORDER BY seq""",(p,)):
        b = json.loads(e["payload"])
        if e["action"]=="命名" and b["target"]==c:
            topic = b["topic"]
        if e["action"]=="接入" and e["chat"]==c:
            epoch = b.get("generation",1)
        if e["action"]=="接管":
            if b["previous"]==c:
                successor = e["chat"]
                epoch = max(1,b["epoch"]-1)
            if e["chat"]==c:
                predecessor,successor,epoch = b["previous"],None,b["epoch"]
            if c in (e["chat"],b["previous"]):
                chain.append(dict(previous=b["previous"],successor=e["chat"],generation=b["epoch"],
                                  version=e["version"]))
    if hist:
        epoch = 0
    if c==n["owner"]:
        epoch = n["epoch"]
    loc = local(db,p,c)
    topic = topic or loc.get("alias","")
    if not topic and role!="主":
        topic = ("历史资料 " if hist else "对话 ")+c[1:7]
    display = p.rsplit("/",1)[0] if hist else p
    desired = title(display,role,epoch,topic)
    return dict(path=display,chat=c,role=role,level=display.count("/")+1,generation=epoch,
                topic=topic,title=desired,previous=predecessor,successor=successor,transfers=chain,
                historical=hist,bound=bool(loc),auto=not loc.get("manual"),pending=bool(loc and not loc["manual"]
                and loc["applied"]!=desired))


def describe(db,p,c):
    """仅提供已由本机真实 ID 绑定的改名作业，迁移包中的文本不能触发远端改名。"""
    info = profile(db,p,c)
    if not info["pending"]:
        return None
    loc = local(db,p,c)
    return dict(path=p,chat=c,threadId=loc["thread_id"],title=info["title"],lastApplied=loc["applied"])


def enrich(db,p,c,source,result,others=()):
    bind(db,p,c,source)
    mine = profile(db,p,c)
    result.update(role=mine["role"],title=mine["title"])
    pending = [describe(db,p,target) for target in dict.fromkeys([c,*others]) if target]
    if any(pending):
        result["rename"] = [x for x in pending if x]
    return result


def listing(db,p):
    active, archives = [], []
    sql = "SELECT path,chat FROM chats WHERE "+SCOPE+" AND path IN (SELECT path FROM live_nodes) ORDER BY path,chat"
    for r in db.execute(sql,(p,p,p)):
        item = profile(db,r["path"],r["chat"])
        (archives if item["historical"] else active).append(item)
    return dict(path=p,threads=active,history=archives)


def confirm(db,p,actor,target,applied,original):
    if target!=actor:
        access(db,p,actor,manage=True)
    loc = local(db,p,target)
    require(loc and not loc["manual"], "无本机绑定或已停用自动命名")
    require(profile(db,p,target)["title"]==applied, "标题已更新，旧回执失效")
    require(loc["original"] is not None or original is not None, "首次同步请提供改名前的标题")
    db.execute("UPDATE local_titles SET original=coalesce(original,?),applied=? WHERE path=? AND chat=?",
               (original,applied,p,target))
    return dict(path=p,chat=target,synced=True)


def edit(db,p,actor,a):
    target = getattr(a,"target",None) or actor
    role,auto = getattr(a,"role",None),getattr(a,"auto_title",None)
    before = profile(db,p,target)
    if target!=actor or role:
        access(db,p,actor,manage=True)
    elif before["role"] not in ("补","停"):
        access(db,p,actor)
    if role:
        require(a.authorization and a.authorization.strip(), "调整角色需记录用户本次指令")
        require(before["role"]!="主", "请先完成交接再变更原主力角色")
        require(not before["historical"], "历史资料仅作参考，请在工作节点中登记角色")
        if before["role"]!=role:
            flag = {"协":0,"补":1,"停":2}[role]
            db.execute("UPDATE chats SET retired=? WHERE path=? AND chat=?",(flag,p,target))
            log(db,p,actor,"角色",dict(target=target,old=before["role"],role=role,
                                     authorization=short(a.authorization,500)))
    if a.topic is not None:
        name = short(" ".join(a.topic.split()),32)
        require(name,"请提供非空主题")
        if before["topic"]!=name:
            log(db,p,actor,"命名",dict(target=target,old=before["topic"],topic=name))
    if auto:
        require(local(db,p,target), "需要先登记真实宿主标识")
        if auto=="on":
            db.execute("UPDATE local_titles SET manual=1 WHERE thread_id=?",(local(db,p,target)["thread_id"],))
        db.execute("UPDATE local_titles SET manual=? WHERE path=? AND chat=?",(int(auto=="off"),p,target))
    item = profile(db,p,target)
    job = describe(db,p,target)
    return dict(thread=item,rename=[job] if job else [])


def propose(db,p,actor,a):
    require(not a.goal and not a.drop and not a.request and not a.approve, "补充对话只能登记补充说明和候选文件")
    candidate = []
    for kind,specs in (("file",a.file),("detail",a.detail)):
        for spec in specs:
            name,sep,src = spec.partition("=")
            require(sep and src,"请使用 名称=来源文件")
            check_name(name)
            body = Path(src).read_bytes()
            if kind=="detail":
                body.decode("utf-8")
            h = digest(body)
            db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)",(h,body))
            candidate.append(dict(kind=kind,name=name,hash=h))
    require(len({(x["kind"],x["name"]) for x in candidate})==len(candidate),"候选条目重复")
    status = {k:short(getattr(a,k)) for k in ("state","note","todo","blocker") if getattr(a,k) is not None}
    if candidate or status:
        require(a.base==node(db,p)["revision"],"请核对当前版本后再提交补充成果")
        v = log(db,p,actor,"补充",dict(candidate=candidate,status=status,basis=a.base))
        return dict(candidate=v,submitted=True)
    return {}


def candidates(db,p):
    result = {}
    for e in db.execute("SELECT * FROM events WHERE "+SCOPE+" AND action IN ('补充','采用','退回') ORDER BY seq",(p,p,p)):
        b = json.loads(e["payload"])
        if e["action"]=="补充":
            result[e["version"]] = dict(path=e["path"],chat=e["chat"],version=e["version"],time=e["time"],**b)
        else:
            result.pop(b["proposal"],None)
    return [r for r in result.values() if one(db,"SELECT 1 FROM live_nodes WHERE path=?",r["path"])]


def review(db,p,version,name,kind):
    for row in candidates(db,p):
        if row["path"]==p and row["version"]==version:
            for item in row["candidate"]:
                if (item["kind"],item["name"])==(kind,name):
                    return item
    require(False,"此节点没有指定的待审核条目")


def jobs(db,p,actor):
    access(db,p,actor,manage=True)
    result = []
    if one(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_titles'"):
        for r in db.execute("SELECT path,chat FROM local_titles WHERE "+SCOPE+
                            " AND manual=0 AND path IN (SELECT path FROM live_nodes)",(p,p,p)):
            job = describe(db,r["path"],r["chat"])
            if job:
                result.append(job)
    return dict(path=p,rename=result)


def decide(db,p,actor,a):
    from project_io import file_bytes
    access(db,p,actor,manage=True)
    require(a.authorization and a.authorization.strip(),"请提供用户选定或退回该候选的依据")
    chosen = a.accept or a.reject
    row = next((r for r in candidates(db,p) if r["version"]==chosen and r["path"]==p),None)
    require(row,"候选不存在、已处理或需要指定所属节点")
    basis = node(db,p)["revision"]
    require(a.base==basis, "请核对最新内容版本")
    require(not a.accept or row["basis"]==basis,"提交后正式内容已变化，请复核后重新提交候选")
    items = row["candidate"] if a.accept else []
    v = log(db,p,actor,"采用" if a.accept else "退回",dict(proposal=chosen,items=items,
            basis=basis,authorization=short(a.authorization,500)))
    for x in items:
        require(x["kind"] in ("file","detail"), "候选类型无效")
        check_name(x["name"])
        file_bytes(db,x["hash"])
        db.execute("INSERT OR REPLACE INTO items VALUES(?,?,?,?,?)",(p,x["kind"],x["name"],v,x["hash"]))
    if items:
        db.execute("UPDATE nodes SET revision=? WHERE path=?",(v,p))
    return dict(path=p,version=v,accepted=bool(a.accept),base=node(db,p)["revision"])
