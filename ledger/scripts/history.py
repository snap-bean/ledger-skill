"""按节点重放增量历史。所有版本都追加，回退不删除后续记录。"""
import json

from ledger import check_name, digest, encoded, require, uid
from tree import SCOPE, access, log, now, one, rows, short

STATUS = ("state", "note", "todo", "blocker")


def initial():
    return dict(state="已接入", note="", todo="", blocker="")


def latest(db, p):
    return one(db, "SELECT version FROM events WHERE "+SCOPE+" ORDER BY seq DESC LIMIT 1", p,p,p)["version"]


def stage(db, p, chat, name):
    name = short(name.strip(), 80)
    require(name and not (name.startswith("V") and len(name)==33), "请用简短的阶段名，避开版本号")
    require(not any(json.loads(r[0])["stage"] == name for r in db.execute(
        "SELECT payload FROM events WHERE path=? AND action='阶段'", (p,))), "该节点已有同名阶段，请换名")
    return log(db, p, chat, "阶段", {"stage": name})


def resolve(db, p, ref):
    event = one(db, "SELECT * FROM events WHERE version=? AND "+SCOPE, ref,p,p,p)
    if not event:
        event = next((dict(r) for r in db.execute(
            "SELECT * FROM events WHERE path=? AND action='阶段'", (p,))
                      if json.loads(r["payload"])["stage"] == ref), None)
    require(event, "此范围内找不到指定版本或阶段")
    # 同一笔回退可影响多个节点。选择其中任何一条都定位到该事务在本范围内的末尾。
    batch = json.loads(event["payload"]).get("batch")
    if batch:
        for r in db.execute("SELECT * FROM events WHERE "+SCOPE+" AND seq>? ORDER BY seq",
                            (p,p,p,event["seq"])):
            if json.loads(r["payload"]).get("batch") != batch:
                break
            event = dict(r)
    return event


def replay(db, p, ref):
    end = resolve(db, p, ref)
    tree = {}
    query = "SELECT * FROM events WHERE "+SCOPE+" AND seq<=? ORDER BY seq"
    for e in db.execute(query, (p,p,p,end["seq"])):
        path, chat, action = e["path"], e["chat"], e["action"]
        body = json.loads(e["payload"])
        if action == "封存":
            tree.pop(path, None)
            continue
        if action in ("建立", "恢复节点"):
            tree[path] = dict(goal=body["goal"], items={}, chats={})
        if path not in tree:
            continue
        state = tree[path]
        if body.get("goal"):
            state["goal"] = body["goal"]
        if action == "接入":
            state["chats"].setdefault(chat, initial())
        if action == "接管":
            before = state["chats"].pop(body["previous"], None)
            if before:
                state["chats"][chat] = before
        if body.get("changes"):
            state["chats"].setdefault(chat, initial()).update(body["changes"])
        if "statuses" in body:
            state["chats"] = body["statuses"]
        for item in body.get("items", ()):
            key = item["kind"], item["name"]
            check_name(item["name"])
            require(item["kind"] in ("file", "detail", "archive"), "历史条目类型无效")
            if item["hash"] is None:
                state["items"].pop(key, None)
            else:
                state["items"][key] = dict(item, path=path, version=e["version"])
    require(p in tree, "所选阶段中没有该节点，请从上级查看")
    return end, tree


def current(db, p):
    tree = {r["path"]: dict(goal=r["goal"], items={}, chats={}) for r in
            db.execute("SELECT path,goal FROM live_nodes WHERE "+SCOPE,(p,p,p))}
    for r in db.execute("SELECT * FROM items WHERE "+SCOPE,(p,p,p)):
        if r["path"] in tree:
            tree[r["path"]]["items"][r["kind"],r["name"]] = dict(r)
    for r in db.execute("SELECT * FROM chats WHERE retired=0 AND "+SCOPE,(p,p,p)):
        if r["path"] in tree:
            tree[r["path"]]["chats"][r["chat"]] = {k:r[k] for k in STATUS}
    return tree


def align_chats(db, path, seq, desired):
    # 移交后沿用当前会话身份。历史进度跟随当时负责人的移交链，后来加入的会话清空工作摘要。
    past = dict(desired)
    for e in db.execute("SELECT chat,payload FROM events WHERE path=? AND seq>? AND action='接管' ORDER BY seq",
                        (path,seq)):
        prior = past.pop(json.loads(e["payload"])["previous"], None)
        if prior:
            past[e["chat"]] = prior
    return {r["chat"]:past.get(r["chat"],initial()) for r in db.execute(
        "SELECT chat FROM chats WHERE path=? AND retired=0",(path,))}


def differences(db, p, end, target):
    live = current(db,p)
    plan = []
    for path in sorted(set(live) | set(target)):
        old, new = live.get(path), target.get(path)
        if not new:
            plan.append(dict(path=path, action="封存", files=len(old["items"]), statuses=len(old["chats"])))
            continue
        new["chats"] = align_chats(db,path,end["seq"],new["chats"])
        prev = old or dict(goal=None, items={}, chats={})
        changes = []
        for k in sorted(set(prev["items"]) | set(new["items"])):
            a, b = prev["items"].get(k), new["items"].get(k)
            if a and b and a["hash"]==b["hash"]:
                continue
            changes.append(dict(kind=k[0], name=k[1], action="移出" if not b else "恢复" if not a else "替换"))
        statuses = sum(prev["chats"].get(c)!=s for c,s in new["chats"].items())
        goal = prev["goal"] != new["goal"]
        if changes or statuses or goal:
            plan.append(dict(path=path, action="回退" if old else "恢复节点", items=changes,
                             statuses=statuses, goal=goal))
    return plan


def preview(db, p, ref):
    end, target = replay(db,p,ref)
    plan = differences(db,p,end,target)
    tip = latest(db,p)
    expect = digest(encoded([p,end["version"],tip,plan]))
    return dict(path=p, at=end["version"], time=end["time"], current=tip, expect=expect,
                changes=plan), target


def rollback(db, p, chat, ref, expect, authorization):
    from project_io import file_bytes
    access(db,p,chat,manage=True)
    require(authorization and authorization.strip(), "请记录用户本次明确要求回退的原话")
    info, target = preview(db,p,ref)
    require(expect and info["expect"]==expect, "请先查看回退预览。若子树已有新进展，需重新核对")
    require(info["changes"], "当前工作已与目标阶段一致")
    before = log(db,p,chat,"回退前",dict(target=info["at"], previous=info["current"]))
    batch = uid("B")
    for row in info["changes"]:
        path = row["path"]
        body = dict(batch=batch, items=[])
        if row["action"]=="封存":
            db.execute("DELETE FROM items WHERE path=?",(path,))
            db.execute("DELETE FROM tickets WHERE path=?",(path,))
        else:
            state = target[path]
            body.update(goal=state["goal"], statuses=state["chats"])
            db.execute("UPDATE nodes SET goal=? WHERE path=?", (state["goal"],path))
            for who, values in state["chats"].items():
                db.execute("UPDATE chats SET state=?,note=?,todo=?,blocker=?,updated=? WHERE path=? AND chat=?",
                           (*(values[k] for k in STATUS), now(),path,who))
            for change in row["items"]:
                key = change["kind"], change["name"]
                h = state["items"].get(key,{}).get("hash")
                if h:
                    file_bytes(db,h)
                body["items"].append(dict(kind=key[0],name=key[1],hash=h))
        v = log(db,path,chat,row["action"],body)
        db.execute("UPDATE nodes SET revision=? WHERE path=?", (v,path))
        for f in body["items"]:
            db.execute("DELETE FROM items WHERE path=? AND kind=? AND name=?", (path,f["kind"],f["name"]))
            if f["hash"]:
                db.execute("INSERT INTO items VALUES(?,?,?,?,?)",(path,f["kind"],f["name"],v,f["hash"]))
    v = log(db,p,chat,"回退完成",dict(batch=batch, target=info["at"], undo=before,
                                   authorization=short(authorization,500), affected=len(info["changes"])))
    return dict(path=p, version=v, restored=info["at"], undo=before, affected=len(info["changes"]))
