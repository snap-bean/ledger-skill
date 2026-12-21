"""只读导入旧账本。保留全量原始归档，并为每个当前头建立独立的待归类节点。"""
import base64
import json
from pathlib import Path

from ledger import brief_heads, digest, encoded, index, require, validate
from tree import add_node, join, log


def read_old(path):
    raw = (Path(path)/"ledger.json").read_bytes()
    old = json.loads(raw)
    state = old["ledger"]
    validate(state)
    require(old["active"] in state["records"] and old["active"].startswith("M"), "旧账本正式指针无效")
    return state, raw


def copy_heads(db, old, root, chat):
    state, raw = old
    i = index(state)
    briefs = brief_heads(state)
    goal = next(iter(briefs.values())) if len(briefs)==1 else state["title"]+"（请核对旧版说明）"
    add_node(db,root,goal[:500],chat,chat)
    join(db,root,chat)

    def add_items(path, who, values, origin):
        items = []
        for kind, name, body in values:
            h = digest(body)
            db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)",(h,body))
            items.append(dict(kind=kind,name=name,hash=h))
        status = db.execute("SELECT state,note,todo,blocker FROM chats WHERE path=? AND chat=?", (path,who)).fetchone()
        v = log(db,path,who,"接入旧版",dict(items=items,origin=origin,changes=dict(status)))
        db.executemany("INSERT INTO items VALUES(?,?,?,?,?)",
                       [(path,x["kind"],x["name"],v,x["hash"]) for x in items])
        db.execute("UPDATE nodes SET revision=? WHERE path=?",(v,path))

    add_items(root,chat,[("archive","ledger.json",raw),("detail","项目说明",encoded(briefs)),
                         ("detail","旧版任务",encoded(i["tasks"])),("detail","旧版分歧",encoded(i["conflicts"]))],
              state["project"])
    for c, heads in i["heads"].items():
        for v in heads:
            r = state["records"][v]
            path = root+"/"+c+("-"+v if len(heads)>1 else "")
            add_node(db,path,(r["summary"].strip() or "旧版工作")[:500],chat,None)
            db.execute("INSERT INTO chats VALUES(?,?,?,?,?,?,?,0)",
                       (path,c,"待归类",r["summary"][:180],str(r["context"].get("下一步",""))[:180],
                        str(r["context"].get("问题与阻塞",""))[:180],r["time"]))
            material = [("detail","旧版上下文",encoded(r["context"])),("detail","任务变更",encoded(r["tasks"]))]
            for name,h in r["files"].items():
                # 曾经归档的原始证据不作为产品文件发布。
                kind = "archive" if name.startswith("evidence/") else "file"
                material.append((kind,name,base64.b64decode(state["blobs"][h],validate=True)))
            add_items(path,c,material,v)
