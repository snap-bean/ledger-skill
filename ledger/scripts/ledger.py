#!/usr/bin/env python3
"""项目账单 1.0。六个面向用户的入口，数据提交采用文件锁和原子替换。"""
import argparse
import base64
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def uid(prefix):
    return prefix + uuid.uuid4().hex


def ident(value, prefix):
    require(isinstance(value, str) and re.fullmatch(prefix + "[a-f0-9]{32}", value),
            "编号格式错误：" + str(value))


def check_name(name):
    require(isinstance(name, str) and name and len(name) <= 240, "无效的快照相对路径")
    for part in name.split("/"):
        require(part not in ("", ".", "..") and not re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved(),
                "快照路径不可移植：" + name)


def check_paths(names):
    import unicodedata
    seen, dirs = set(), set()
    for name in sorted(names):
        check_name(name)
        key = unicodedata.normalize("NFC", name).casefold()
        parents = {"/".join(key.split("/")[:i]) for i in range(1, key.count("/") + 1)}
        require(key not in seen | dirs and not parents & seen, "文件路径冲突：" + name)
        seen.add(key)
        dirs.update(parents)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def lock(root):
    root.mkdir(parents=True, exist_ok=True)
    # 操作系统在进程退出时释放锁。锁文件持续保留，避免竞争者锁住不同 inode。
    with (root / ".lock").open("a+b") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        yield


def jsonfile(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def blank(title):
    return dict(format=1, project=uid("P"), title=title, records={}, blobs={})


def put(s, prefix, data):
    key = uid(prefix)
    record = dict(data, time=datetime.now(timezone.utc).isoformat())
    s["records"][key] = dict(record, sha256=digest(encoded(record)))
    return key


def blob(s, data):
    key = digest(data)
    s["blobs"][key] = base64.b64encode(data).decode("ascii")
    return key


def ancestors(s):
    # 迭代拓扑排序同时检查所有固定引用。
    from graphlib import TopologicalSorter
    graph = {k: set(r["parents"] + r["deps"] + r["masters"]) if k.startswith("V")
             else set(r["versions"] + r["parents"]) for k, r in s["records"].items()}
    require(all(p in graph for links in graph.values() for p in links), "历史引用缺失")
    reach = {}
    for k in TopologicalSorter(graph).static_order():
        reach[k] = set(graph[k])
        for p in graph[k]:
            reach[k].update(reach[p])
    return reach


def validate(s):
    require(s["format"] == 1 and isinstance(s["title"], str), "不支持的账单格式")
    ident(s["project"], "P")
    for h, value in s["blobs"].items():
        require(digest(base64.b64decode(value, validate=True)) == h, "快照摘要错误")
    for k, r in s["records"].items():
        ident(k, "[VM]")
        require(digest(encoded({n: v for n, v in r.items() if n != "sha256"})) == r["sha256"],
                "记录摘要错误：" + k)
        for n,prefix in (("agent","A"), ("device","D")):
            ident(r[n], prefix)
        if k.startswith("M"):
            for v in r["versions"]:
                ident(v, "V")
            for p in r["parents"]:
                ident(p,"M")
            continue
        ident(r["chat"], "C")
        for p in r["parents"] + r["deps"]:
            ident(p,"V")
        for p in r["parents"]:
            require(s["records"][p]["chat"] == r["chat"], "父版本属于其他对话")
        for p in r["masters"]:
            ident(p,"M")
        for task, state in r["tasks"].items():
            ident(task,"T")
            require(isinstance(state,str) and state.strip(), "任务状态为空")
        check_paths(r["files"])
        for name in r.get("removed",[]):
            check_name(name)
            require(name not in r["files"], "同时标为存在和删除的路径")
        for h in r["files"].values():
            require(h in s["blobs"], "文件内容缺失")
        require(r["kind"] in ("NATIVE","IMPORTED","REFERENCE_ONLY","RECONSTRUCTED")
                and isinstance(r["context"],dict) and isinstance(r["refs"],list)
                and isinstance(r["summary"],str), "版本字段错误")
    reach = ancestors(s)
    require(any(k.startswith("M") for k in reach), "缺少初始化总账单")
    return reach


def latest(keys, reach):
    keys = set(keys)
    superseded = set()
    for k in keys:
        superseded.update(reach[k] & keys)
    return sorted(keys - superseded)


def index(s, versions=None):
    records = s["records"]
    keys = sorted(k for k in records if k.startswith("V")) if versions is None else sorted(versions)
    reach = ancestors(s)
    chats, tasks = {}, {}
    for k in keys:
        r = records[k]
        chats.setdefault(r["chat"], []).append(k)
        for task in r["tasks"]:
            tasks.setdefault(task, []).append(k)
    # 只有同一对话显式的 parents 推进其子账单。
    parents = {p for k in keys for p in records[k]["parents"]}
    heads = {c: sorted(set(v) - parents) for c,v in chats.items()}
    # 任务只被有意接续的任务更新取代；读过总账单不等于合并。
    task_reach = {}
    for k in reach:
        if k.startswith("V"):
            preds = records[k]["parents"] + records[k]["deps"]
            task_reach[k] = set(preds)
            for p in preds:
                task_reach[k].update(task_reach[p])
    states = {t:{k:records[k]["tasks"][t] for k in latest(v,task_reach)} for t,v in tasks.items()}
    file_heads = {}
    for vs in heads.values():
        for k in vs:
            for name in records[k].get("removed",[]):
                file_heads.setdefault(name,{})[k]=None
            for name,h in records[k]["files"].items():
                file_heads.setdefault(name,{})[k]=h
    file_conflicts={}
    for name,values in file_heads.items():
        tips=latest(values,task_reach)
        if len({values[k] for k in tips})>1:
            file_conflicts[name]={k:values[k] for k in tips}
    timeline={}
    nodes={}
    agents={}
    for k in keys:
        r=records[k]
        timeline[k]={n:r[n] for n in ("time","chat","device","agent","summary","source","kind")}
        nodes.setdefault(r["device"],set()).add(r["agent"])
        agents[r["agent"]]=dict(name=r["agent_name"],device=r["device"])
    for vs in chats.values():
        vs.sort(key=lambda k:(records[k]["time"],k))
    return dict(project=s["project"], title=s["title"], versions=keys, conversations=chats,
                timeline=timeline, devices={d:sorted(v) for d,v in nodes.items()},agents=agents,
                heads=heads, tasks=states, conflicts=dict(files=file_conflicts,
                    conversations=[c for c,v in heads.items() if len(v)>1],
                    tasks=[t for t,v in states.items() if len(set(v.values()))>1]))


def masters(s):
    return latest([k for k in s["records"] if k.startswith("M")], ancestors(s))


def actor(root, a):
    p = root / "local.json"
    data = jsonfile(p) if p.exists() else dict(device=uid("D"), agents={})
    agent = a.agent
    if agent not in data["agents"]:
        data["agents"][agent] = uid("A")
    atomic(p, encoded(data))
    return dict(device=data["device"], agent=data["agents"][agent], agent_name=agent)


def master(s, who, reason):
    return put(s,"M",dict(who, parents=masters(s), versions=index(s)["versions"], reason=reason))


def version(s, who, chat, parents, deps, summary, context, files, tasks,
            kind="NATIVE", source="", refs=None, active=None, removed=()):
    return put(s,"V",dict(who, chat=chat, parents=parents, deps=deps, masters=[active] if active else [],
                          summary=summary, context=context, files=files, tasks=tasks,
                          kind=kind, source=source, refs=refs or [], removed=sorted(removed)))


def report(s, i):
    lines = ["# " + s["title"], "", "项目 " + s["project"], "",
             "## 对话进展", ""]
    for c, vs in i["heads"].items():
        for v in vs:
            lines.append(f"- {c} · {v} · {s['records'][v]['summary']}")
    lines += ["", "## 任务状态", ""]
    for t, states in i["tasks"].items():
        lines.append("- " + t + " · " + " / ".join(states.values()))
    return "\n".join(lines)+"\n"


def commit(root, s, active):
    validate(s)
    require(active.startswith("M") and active in s["records"], "当前正式版本缺失")
    # 唯一事务提交点。Markdown 和注册表均可从本文件重建。
    atomic(root/"ledger.json", encoded(dict(active=active, ledger=s)))
    i = index(s)
    atomic(root/"registry.json", encoded(dict(i, active=active, master_heads=masters(s))))
    for c, vs in i["heads"].items():
        rows = ["# 子账单 " + c, ""]
        for v in vs:
            r=s["records"][v]
            rows += [v, "", r["summary"], "", "```json", encoded(r).decode().strip(), "```",""]
        atomic(root/"conversations"/c/"LEDGER.md", "\n".join(rows).encode())
    data = ("正式版本 "+active+"\n\n"+report(s,index(s,s["records"][active]["versions"]))).encode()
    p=root/"MASTER_LEDGER.md"
    if not p.exists() or p.read_bytes()!=data:
        atomic(p,data)


def attach(s, who, a, active):
    base = a.base
    if base:
        ident(base,"V")
        prev=s["records"][base]
    else:
        prev={}
    chat=a.chat or ("C"+uuid.uuid5(uuid.UUID(s["project"][1:]),a.source).hex
                    if a.source else uid("C"))
    ident(chat,"C")
    existing=any(r.get("chat")==chat for r in s["records"].values())
    require(not existing or (base and prev["chat"]==chat), "已有对话必须指定实际加载的 --base")
    parents=[base] if existing else []
    for other in a.merge_parent:
        require(existing and s["records"][other]["chat"] == chat, "只能合并本对话的已保存版本")
        if other not in parents:
            parents.append(other)
    deps=list(dict.fromkeys(a.dep + ([base] if base and not existing else [])))
    for v in deps:
        ident(v,"V")
        require(v in s["records"], "引用版本不存在")
    context=dict(prev.get("context",{}))
    if a.context:
        patch=jsonfile(a.context)
        require(isinstance(patch,dict), "上下文应为 JSON 对象")
        context.update(patch)
    files=dict(prev.get("files",{}))
    for name in a.drop:
        del files[name]
    for spec in a.file:
        name, sep, path=spec.partition("=")
        require(sep, "文件参数应为 相对名=来源路径")
        check_name(name)
        files[name]=blob(s,Path(path).read_bytes())
    tasks={}
    for spec in a.task:
        t,sep,state=spec.partition("=")
        require(sep and state.strip(), "任务参数应为 T编号=状态 或 new=状态")
        t=uid("T") if t=="new" else t
        ident(t,"T")
        tasks[t]=state
    known=set(prev.get("removed",[])) | set(prev.get("files",{}))
    for key in a.merge_parent:
        known.update(s["records"][key].get("removed",[]))
        known.update(s["records"][key]["files"])
    v=version(s,who,chat,parents,deps,a.note,context,files,tasks,source=a.source or (prev.get("source","") if existing else ""),
              active=active,removed=known-set(files))
    return dict(chat=chat,version=v,tasks=tasks,context=context,files=files)


def import_history(s,who,path,active):
    f=Path(path).resolve()
    catalog=jsonfile(f)
    require(isinstance(catalog["roots"],list) and isinstance(catalog["sources"],dict),
            "历史清单结构无效")
    pending=[(uri,False) for uri in sorted(catalog["roots"],reverse=True)]
    seen=set()
    result={}
    while pending:
        uri,ready=pending.pop()
        if not ready and uri in seen:
            continue
        require(isinstance(uri,str) and uri.strip(), "来源标识为空")
        seen.add(uri)
        entry=catalog["sources"].get(uri,{})
        refs=entry.get("refs",[])
        require(isinstance(refs,list) and all(isinstance(x,str) for x in refs),"历史引用应为列表")
        if not ready:
            pending.append((uri,True))
            pending.extend((ref,False) for ref in refs if ref not in seen)
            continue
        deps=sorted({result[ref]["version"] for ref in refs if ref in result})
        # 环路仅在可按证据顺序落盘的一端固定版本；双方都保留原始来源标识。
        chat="C"+uuid.uuid5(uuid.UUID(s["project"][1:]),uri).hex
        files={}
        kind="REFERENCE_ONLY"
        if entry.get("file"):
            raw=(f.parent/entry["file"]).resolve()
            require(f.parent in raw.parents, "历史文件必须位于清单目录内")
            if raw.is_file():
                files["evidence/"+raw.name]=blob(s,raw.read_bytes())
                kind=entry.get("kind","IMPORTED")
                require(kind in ("IMPORTED","RECONSTRUCTED"), "历史来源类型错误")
        prior=[k for k,r in s["records"].items() if r.get("chat")==chat and r.get("source")==uri]
        context=entry.get("context",{}) if files else {"missing":"缺少可读取的原文"}
        missing_artifacts=[]
        if files:
            for name,rel in entry.get("artifacts",{}).items():
                check_name(name)
                require(not name.startswith("evidence/"), "evidence/ 专用于历史来源")
                artifact=(f.parent/rel).resolve()
                require(f.parent in artifact.parents, "成果文件必须位于清单目录内")
                if artifact.is_file():
                    files[name]=blob(s,artifact.read_bytes())
                else:
                    missing_artifacts.append(name)
        if missing_artifacts:
            context=dict(context,缺失成果=sorted(missing_artifacts))
        summary=entry.get("summary",uri) if files else "待补充原文 "+uri
        # 保持证据与历史结论关联；缺失清单条目不能替代先前已读原文。
        tasks = entry.get("tasks",{}) if files else {}
        matches=[v for v in prior if all(s["records"][v][n]==val for n,val in
                 (("kind",kind),("files",files),("refs",refs),("context",context),("summary",summary),("tasks",tasks),("deps",deps)))]
        if matches:
            v=matches[0]
        elif not files and any(s["records"][v]["files"] for v in prior):
            v=next(v for v in reversed(prior) if s["records"][v]["files"])
        else:
            ps=latest(prior,ancestors(s))
            v=version(s,who,chat,ps,deps,summary,context,files,tasks,
                      kind,uri,refs,active)
        result[uri]=dict(chat=chat,version=v,kind=s["records"][v]["kind"])
    return result


def exchange(s, other):
    validate(other)
    require(s["project"]==other["project"] and s["title"]==other["title"], "项目不匹配")
    for table in ("records","blobs"):
        for k,v in other[table].items():
            require(k not in s[table] or s[table][k]==v, "相同编号内容冲突："+k)
            s[table][k]=v


def outside(path,root):
    path=Path(path).resolve()
    require(path!=root and root not in path.parents, "请选择账单目录之外的位置")
    return path


def export(s,active,out):
    raw=encoded(dict(active=active,ledger=s))
    require(len(raw)<=256*1024*1024, "超过本版单包 256 MiB 上限")
    with zipfile.ZipFile(out,"x",zipfile.ZIP_DEFLATED) as z:
        z.writestr("bundle.json",raw)
        z.writestr("SHA256",digest(raw))


def read_bundle(path):
    with zipfile.ZipFile(path) as z:
        require(sorted(z.namelist())==["SHA256","bundle.json"],"离线包目录不符合协议")
        require(z.getinfo("bundle.json").file_size<=256*1024*1024 and
                z.getinfo("SHA256").file_size==64,"离线包过大或校验项无效")
        raw=z.read("bundle.json")
        require(z.read("SHA256").decode()==digest(raw), "离线包摘要不匹配")
    data=json.loads(raw)
    validate(data["ledger"])
    require(data["active"] in masters_or_history(data["ledger"]), "总账单指针无效")
    return data


def masters_or_history(s):
    return {k for k in s["records"] if k.startswith("M")}


def restore(root,s,active,a,who):
    v=a.version
    r=s["records"][v]
    dest=outside(a.to,root)
    require(not dest.exists(), "恢复目标必须为全新目录")
    dest.parent.mkdir(parents=True,exist_ok=True)
    # 目标目录以独占创建预留；失败时工具只清理自己创建的临时目录。
    import shutil
    stage=Path(tempfile.mkdtemp(dir=dest.parent))
    try:
        branch=copy.deepcopy(s)
        keys=[v] if v.startswith("V") else sum(index(s,r["versions"])["heads"].values(),[])
        reach=ancestors(s)
        keep=reach[v] | {v}
        if v.startswith("M"):
            active=v
        elif r["masters"]:
            active=r["masters"][0]
        else:
            # 首次补建的节点早于初始化快照。保留该正式快照及其全部依赖。
            active=next(k for k,record in s["records"].items()
                        if k.startswith("M") and not record["parents"])
            keep.update(reach[active] | {active})
        branch["records"]={k:s["records"][k] for k in keep}
        used={h for rec in branch["records"].values() for h in rec.get("files",{}).values()}
        branch["blobs"]={h:s["blobs"][h] for h in used}
        restored=[]
        for k in keys:
            rec=s["records"][k]
            chat=uid("C")
            new=version(branch,who,chat,[],[k],"恢复自 "+k,rec["context"],rec["files"],{},active=active,removed=rec.get("removed",[]))
            restored.append(dict(chat=chat,version=new,source=k))
            for name,h in rec["files"].items():
                p=stage/"files"/chat/name
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(base64.b64decode(s["blobs"][h]))
        atomic(stage/"book"/"local.json", (root/"local.json").read_bytes())
        commit(stage/"book",branch,active)
        dest.mkdir()
        for item in stage.iterdir():
            item.rename(dest/item.name)
    finally:
        shutil.rmtree(stage)
    return dict(book=str(dest/"book"),branches=restored,active=active)


def parser():
    p=argparse.ArgumentParser(description="项目账单 · 本地工具")
    p.add_argument("--root",type=Path,default=Path("账单"),help="专用账单目录，默认为 ./账单")
    p.add_argument("--agent",default="本地智能体",help="当前执行者的稳定名称")
    sub=p.add_subparsers(dest="cmd",required=True)
    c=sub.add_parser("建立账单")
    c.add_argument("--title",default="项目账单")
    c.add_argument("--history")
    c=sub.add_parser("接入账单")
    for n in ("chat","base","context"):
        c.add_argument("--"+n)
    c.add_argument("--source",default="")
    c.add_argument("--note",default="接入项目")
    for n in ("dep","task","file","drop","merge-parent"):
        c.add_argument("--"+n,action="append",default=[])
    c=sub.add_parser("刷新账单")
    c.add_argument("--authorization",required=True)
    c=sub.add_parser("查看账单")
    c.add_argument("--version")
    c.add_argument("--search")
    c=sub.add_parser("同步账单")
    g=c.add_mutually_exclusive_group(required=True)
    g.add_argument("--export",dest="out")
    g.add_argument("--import",dest="incoming")
    c=sub.add_parser("恢复账单")
    c.add_argument("--version",required=True)
    c.add_argument("--to",required=True)
    return p


def receipt(root,a,result,action):
    rec=dict(action=action,time=datetime.now(timezone.utc).isoformat(),result=result,
             package=str(a.incoming or a.out))
    atomic(root/"sync"/(uid("S")+".json"),encoded(rec))


def run(a):
    root=a.root.resolve()
    path=root/"ledger.json"
    if a.cmd=="查看账单":
        d=jsonfile(path)
        s=d["ledger"]
        validate(s)
        if a.version:
            r=s["records"][a.version]
            if a.version.startswith("M"):
                return dict(id=a.version,record=r,frozen=index(s,r["versions"]))
            lineage={a.version}
            queue=[a.version]
            while queue:
                rec=s["records"][queue.pop()]
                added=set(rec["parents"]+rec["deps"])-lineage
                queue.extend(added)
                lineage.update(added)
            return dict(id=a.version,record=r,related_tasks=index(s,lineage)["tasks"])
        if a.search:
            return {k:r for k,r in s["records"].items() if a.search.casefold() in
                    (k+encoded(r).decode()).casefold()}
        i=index(s)
        return dict(i,active=d["active"],master_heads=masters(s),
                    pending=sorted(set(i["versions"])-set(s["records"][d["active"]]["versions"])))
    incoming=read_bundle(a.incoming) if a.cmd=="同步账单" and a.incoming else None
    if not path.exists():
        require(a.cmd=="建立账单" or incoming,"请先建立账单或导入离线包")
        require(not root.exists() or not list(root.iterdir()) or
                {x.name for x in root.iterdir()} <= {".lock","local.json"}, "目标目录必须为空")
    with lock(root):
        fresh=not path.exists()
        if fresh:
            s=copy.deepcopy(incoming["ledger"]) if incoming else blank(a.title)
            active=incoming["active"] if incoming else None
        else:
            d=jsonfile(path)
            s,active=d["ledger"],d["active"]
            validate(s)
        if a.cmd=="建立账单":
            who=actor(root,a)
            history=import_history(s,who,a.history,active) if a.history else {}
            if fresh:
                active=master(s,who,"初始化")
            coverage={}
            for row in history.values():
                kind=row["kind"]
                coverage[kind]=coverage.get(kind,0)+1
            result=dict(project=s["project"],active=active,history=history,
                        coverage=coverage,missing=[uri for uri,row in history.items()
                                                  if row["kind"]=="REFERENCE_ONLY"])
        elif a.cmd=="接入账单":
            result=attach(s,actor(root,a),a,active)
        elif a.cmd=="刷新账单":
            require(a.authorization.strip(),"缺少用户本次授权")
            active=master(s,actor(root,a),a.authorization)
            result=dict(active=active)
        elif a.cmd=="恢复账单":
            return restore(root,s,active,a,actor(root,a))
        elif incoming:
            before=0 if fresh else len(s["records"])
            exchange(s,incoming["ledger"])
            result=dict(added=len(s["records"])-before,conflicts=index(s)["conflicts"],
                        master_heads=masters(s),active=active)
        else:
            export(s,active,outside(a.out,root))
            result=dict(package=a.out,records=len(s["records"]))
            receipt(root,a,result,"导出")
            return result
        commit(root,s,active)
        if incoming:
            receipt(root, a, result, "导入")
        return result


if __name__=="__main__":
    try:
        print(encoded(run(parser().parse_args())).decode(),end="")
    except (ValueError, KeyError, TypeError, AttributeError, OSError, zipfile.BadZipFile, RuntimeError) as exc:
        sys.exit("账单操作未完成："+str(exc))
