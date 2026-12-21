#!/usr/bin/env python3
"""项目账单。树状账本使用五个入口，保留 1.x 命令用于旧账本。"""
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
    for k,r in s["records"].items():
        graph[k].update(r.get("brief_basis",[]))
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
        if "project_brief" in r:
            require(isinstance(r["project_brief"],str) and r["project_brief"].strip(),"项目说明不能为空")
        for base in r.get("brief_basis",[]):
            require("project_brief" in s["records"][base],"项目说明基线无效")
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


def brief_heads(s, scope=None):
    records=s["records"]
    changes={k for k in (records if scope is None else scope) if "project_brief" in records[k]}
    superseded={p for k in changes for p in records[k].get("brief_basis",[])}
    return {k:records[k]["project_brief"] for k in sorted(changes-superseded)}


def brief_review(s,a):
    heads=brief_heads(s)
    bases=list(dict.fromkeys(a.brief_base or heads))
    for k in bases:
        require(k in s["records"] and "project_brief" in s["records"][k],"说明基线不存在")
    if a.brief is not None:
        value=a.brief.strip()
        require(value,"请说明项目要解决什么、交付什么以及如何验收")
        old={s["records"][k]["project_brief"] for k in bases}
        if old=={value} and len(bases)==1:
            return dict(brief_basis=bases,brief_review="已按本次进展复核，沿用所读说明")
        require(not heads or a.brief_base,"修改说明需用 --brief-base 指明读过的说明版本")
        return dict(brief_basis=bases,project_brief=value,brief_review="建立或修订项目整体说明")
    require(heads,"建账或补录旧账本时，必须先用 --brief 写明项目整体说明")
    require(a.brief_review and a.brief_review.strip(),"本次更新须提供新版 --brief，或用 --brief-review 记录复核结论")
    return dict(brief_basis=bases,brief_review=a.brief_review.strip())


def master(s, who, reason, review):
    return put(s,"M",dict(who, parents=masters(s), versions=index(s)["versions"], reason=reason, **review))


def version(s, who, chat, parents, deps, summary, context, files, tasks,
            kind="NATIVE", source="", refs=None, active=None, removed=(), review=None):
    return put(s,"V",dict(who, chat=chat, parents=parents, deps=deps, masters=[active] if active else [],
                          summary=summary, context=context, files=files, tasks=tasks,
                          kind=kind, source=source, refs=refs or [], removed=sorted(removed), **(review or {})))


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
    atomic(root/"registry.json", encoded(dict(i, active=active, master_heads=masters(s), project_briefs=brief_heads(s))))
    for c, vs in i["heads"].items():
        rows = ["# 子账单 " + c, ""]
        for v in vs:
            r=s["records"][v]
            rows += [v, "", r["summary"], "", "```json", encoded(r).decode().strip(), "```",""]
        atomic(root/"conversations"/c/"LEDGER.md", "\n".join(rows).encode())
    frozen_briefs=brief_heads(s,ancestors(s)[active]|{active})
    introduction="".join("\n## 项目整体说明\n\n"+value+"\n" for value in frozen_briefs.values())
    data = ("正式版本 "+active+introduction+"\n\n"+report(s,index(s,s["records"][active]["versions"]))).encode()
    p=root/"MASTER_LEDGER.md"
    if not p.exists() or p.read_bytes()!=data:
        atomic(p,data)


def attach(s, who, a, active, review):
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
              active=active,removed=known-set(files),review=review)
    return dict(chat=chat,version=v,tasks=tasks,context=context,files=files)


def import_history(s,who,path,active,review):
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
                      kind,uri,refs,active,review=review)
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


def overview(s, active, root, target, frozen=None):
    """从已验证的账单渲染独立、只读的 HTML 快照。"""
    from html import escape
    automatic=(target is True)
    suffix=("-"+frozen) if automatic and frozen else ""
    if automatic and frozen:
        ident(frozen,"M")
    path=root.with_name(root.name+"-项目总览"+suffix+".html") if automatic else Path(target)
    require(not path.is_symlink(),"总览输出不能是符号链接")
    dest=outside(path,root)
    marker="<!-- ledger-overview "+s["project"]+" "+(frozen or "live")+" -->"
    require(dest.suffix.lower()==".html","请选择 .html 文件")
    if dest.exists():
        require(automatic,"请选择账本外的新 HTML 文件名")
        with dest.open("rb") as f:
            require(f.readline(256).rstrip()==marker.encode(),"同名文件不属于此项目，请指定其他路径")
    records=s["records"]
    if frozen:
        require(frozen in records and frozen.startswith("M"), "HTML 历史视图需要正式 M 编号")
    formal=frozen or active
    i=index(s,records[formal]["versions"] if frozen else None)
    versions=set(i["versions"])
    pending=versions-set(records[formal]["versions"])
    tips={v for vs in i["heads"].values() for v in vs}
    def esc(x):
        return escape(str(x))
    def fmt(value):
        if isinstance(value,list):
            return "、".join(fmt(v) for v in value)
        if isinstance(value,dict):
            return "；".join(k+" · "+fmt(v) for k,v in value.items())
        return str(value)
    def ref(key):
        return '<a class="ref" title="'+esc(key)+'" href="#'+esc(key)+'">'+esc(key[:10])+'</a>'
    def refs(keys):
        return " ".join(ref(k) for k in keys)
    def stamp(r):
        return datetime.fromisoformat(r["time"]).astimezone().strftime("%Y-%m-%d %H:%M %z")
    def row(label,body):
        return '<div class="row"><b>'+esc(label)+'</b><div>'+body+'</div></div>'
    def table(headers,rows,empty):
        if not rows:
            return '<p class="empty">'+esc(empty)+'</p>'
        return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+cell+'</td>' for cell in cells)+'</tr>' for cells in rows)+'</tbody></table></div>'
    sections=[]
    def section(key,title,body):
        sections.append((key,title,'<section id="'+key+'" class="pane"><h2>'+esc(title)+'</h2>'+body+'</section>'))
    latest_first=lambda keys:sorted(keys,key=lambda k:(records[k]["time"],k),reverse=True)
    labels={"NATIVE":"正常保存","IMPORTED":"原文导入","RECONSTRUCTED":"事后重建","REFERENCE_ONLY":"缺少原文"}
    current=[]
    for v in latest_first(tips):
        r=records[v]
        text="".join(row(k,esc(fmt(r["context"][k]))) for k in
                     ("目标","当前工作","已完成","待办","问题与阻塞","下一步") if r["context"].get(k))
        current.append('<article class="workcard"><small>'+esc(r["agent_name"])+' · '+ref(v)+'</small><h3>'+esc(r["summary"])+'</h3>'+text+'</article>')
    section("now","当前工作","".join(current) or '<p class="empty">尚未登记工作对话。</p>')
    tasks=[('<span id="'+task+'">'+esc(task)+'</span>','<br>'.join(esc(state)+' '+ref(v) for v,state in states.items()),
            "有分歧" if task in i["conflicts"]["tasks"] else "已记录") for task,states in i["tasks"].items()]
    section("tasks","任务",table(["任务编号","当前记录与来源","分歧"],tasks,"尚未登记任务。"))
    risk=i["conflicts"]
    issues=[("任务分歧",'<a href="#'+t+'">'+esc(t[:10])+'</a> · '+' / '.join(esc(value)+" "+ref(v) for v,value in i["tasks"][t].items())) for t in risk["tasks"]]
    issues += [("对话分叉",esc(c)+" "+refs(i["heads"][c])) for c in risk["conversations"]]
    scope=(ancestors(s)[formal]|{formal}) if frozen else set(records)
    briefs=brief_heads(s,scope)
    if len(set(briefs.values()))>1:
        issues.append(("项目说明分歧",refs(briefs)+" · 需要核对多个并行说明"))
    for name,values in risk["files"].items():
        issues.append(("文件分歧",esc(name)+" "+'<br>'.join(ref(v)+" "+esc(h or "已删除") for v,h in values.items())))
    for v in latest_first(tips):
        r=records[v]
        if r["kind"]=="REFERENCE_ONLY":
            issues.append(("缺少原文",esc(r["source"])+" "+ref(v)))
        for k in ("问题与阻塞","缺失项","缺失成果","missing"):
            if r["context"].get(k):
                issues.append(("缺失或阻塞",esc(fmt(r["context"][k]))+" "+ref(v)))
    mkeys=({formal} | {k for k in ancestors(s)[formal] if k.startswith("M")}) if frozen else masters_or_history(s)
    mh=latest(mkeys,ancestors(s))
    if len(mh)>1:
        issues.append(("正式账单分叉",refs(mh)))
    section("issues","分歧与缺口",table(["类型","涉及的记录"],issues,"所选范围内没有登记的分歧或缺口。"))
    rows=[(esc(records[v]["agent_name"]),esc(records[v]["chat"]),esc(records[v]["device"]),esc(records[v]["summary"]),ref(v))
          for v in latest_first(tips)]
    section("people","对话与执行者",table(["智能体","对话","设备","最近进展","版本"],rows,"暂无执行记录。"))
    files=[(esc(name),ref(v),esc(records[v]["agent_name"]),'<code>'+esc(h)+'</code>')
           for v in latest_first(tips) for name,h in sorted(records[v]["files"].items())]
    section("files","成果文件",table(["快照路径","来源版本","执行者","SHA-256"],files,"当前对话头没有文件快照。"))
    relationships=[]
    for v in latest_first(versions):
        r=records[v]
        for origin in r["deps"]:
            relationships.append((ref(v)+" "+esc(r["summary"]),"依赖已保存版本",ref(origin)+" "+esc(records[origin]["summary"])))
        for source in r["refs"]:
            relationships.append((ref(v)+" "+esc(r["summary"]),"引用历史来源",esc(source)))
    section("relations","依赖与引用",table(["此版本","关系","依据"],relationships,"暂无跨版本依赖或历史引用。"))
    sync_rows=[]
    if not frozen:
        for path in (root/"sync").glob("S*.json"):
            try:
                receipt_data=jsonfile(path)
                result=receipt_data["result"]
                note=("收到 "+str(result.get("added",0))+" 条新记录" if receipt_data["action"]=="导入"
                      else "包内 "+str(result.get("records",0))+" 条记录")
                sync_rows.append((esc(stamp(receipt_data)),esc(receipt_data["action"]),esc(note),esc(path.stem)))
            except (KeyError,TypeError,ValueError,OSError):
                sync_rows.append(("—","收据无法读取","请检查本机收据",esc(path.stem)))
    sync_note=("历史正式快照未冻结设备本地收据。" if frozen else "本机收据只说明本端已导入或导出；另一端的接收情况以对方收据为准。")
    section("exchange","设备与同步","<p>"+sync_note+"</p>"+table(["本机时间","动作","结果","收据编号"],sorted(sync_rows,reverse=True),"此范围内没有本机收据。"))
    formal_rows=[]
    for k in latest_first(mkeys):
        r=records[k]
        snapshot=index(s,r["versions"])
        summary=("本机正式版本 · " if k==formal else "")+stamp(r)+" · "+str(len(r["versions"]))+" 个版本"
        body=row("正式编号",esc(k))+row("依据",esc(r["reason"]))+row("上一版",refs(r["parents"]) or "初始化")
        body+=row("当时的项目说明","<br>".join(esc(text)+" "+ref(rev) for rev,text in brief_heads(s,ancestors(s)[k]|{k}).items()) or "旧版未登记")
        body+=row("当时的工作",'<br>'.join(ref(v)+" "+esc(records[v]["summary"]) for keys in snapshot["heads"].values() for v in keys) or "暂无")
        body+=row("当时的任务",'<br>'.join(esc(t[:10])+" · "+esc(state)+" "+ref(v) for t,states in snapshot["tasks"].items() for v,state in states.items()) or "暂无")
        body+=row("收录版本",refs(r["versions"]) or "暂无")
        formal_rows.append('<details id="'+k+'"><summary>'+esc(summary)+'</summary>'+body+'</details>')
    section("formal","正式汇总","".join(formal_rows))
    timeline=[]
    for v in latest_first(versions):
        r=records[v]
        details=row("版本编号",esc(v))+row("对话 / 设备 / 智能体",esc(" / ".join(r[k] for k in ("chat","device","agent_name","agent"))))
        details+=row("来源类型",esc(labels[r["kind"]]))+row("来源定位",esc(r["source"] or "未登记"))
        for label,key in (("父版本","parents"),("依赖","deps"),("基于总账单","masters")):
            if r[key]:
                details+=row(label,refs(r[key]))
        if r.get("project_brief"):
            details+=row("项目整体说明",esc(r["project_brief"]))
        if r.get("brief_review"):
            details+=row("说明复核",esc(r["brief_review"])+" "+refs(r.get("brief_basis",[])))
        for key,value in r["context"].items():
            if value:
                details+=row(key,esc(fmt(value)))
        for label,key in (("历史引用","refs"),("任务变更","tasks"),("文件快照","files"),("已删除路径","removed")):
            if r.get(key):
                details+=row(label,esc(fmt(r[key])))
        timeline.append('<details id="'+v+'"><summary><time>'+esc(stamp(r))+'</time> '+esc(r["summary"])+' <small>'+("待汇总" if v in pending else "已汇总")+'</small></summary>'+details+'</details>')
    section("history","历史版本",''.join(timeline) or '<p class="empty">尚未保存对话版本。</p>')
    generated=datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
    next_items=[]
    for v in latest_first(tips):
        todo=records[v]["context"].get("下一步")
        if todo:
            next_items.append('<li>'+esc(fmt(todo))+' '+ref(v)+'</li>')
    attention=('<strong>'+str(len(issues))+' 条待核对记录</strong><p>'+esc("、".join(dict.fromkeys(label for label,_ in issues)))+'</p>' if issues else '<strong>暂无已登记问题</strong>')
    recent=''.join('<li>'+ref(v)+' '+esc(records[v]["summary"])+'</li>' for v in latest_first(pending)[:5])
    brief_html="".join('<p>'+esc(value)+'</p><small>说明来源 '+ref(k)+'</small>' for k,value in briefs.items())
    brief_history=[]
    for k in latest_first(k for k in scope if "project_brief" in records[k]):
        r=records[k]
        brief_history.append((ref(k),esc(stamp(r)),esc(r["project_brief"]),refs(r.get("brief_basis",[])) or "首次"))
    section("description","项目说明沿革",table(["来源","修订时间","整体说明","修订依据版本"],brief_history,"旧账本未登记项目整体说明。"))
    home='<div class="goals"><h3>这个项目要做什么</h3>'+(brief_html or '<p>旧账本缺少项目整体说明，请先补录。</p>')+'<br><a href="#description">查看说明沿革 →</a></div>'
    home+='<div class="overview-grid"><article class="focus"><h3>需要你关注</h3>'+attention+'<a href="#issues">查看分歧与缺口 →</a></article><article class="focus"><h3>下一步</h3><ul>'+(''.join(next_items[:4]) or '<li>尚未登记下一步</li>')+'</ul><a href="#now">查看各对话工作 →</a></article></div>'
    home+='<article class="changes"><h3>上次正式汇总之后</h3><ul>'+(recent or '<li>所选范围内没有待汇总版本。</li>')+'</ul><a href="#history">查看全部版本 →</a></article>'
    sections.insert(0,("home","项目全貌",'<section id="home" class="pane"><h2>项目全貌</h2>'+home+'</section>'))
    nav=''.join('<a href="#'+key+'">'+title+'</a>' for key,title,_ in sections)
    stats=''.join('<div><a href="#'+key+'"><strong>'+str(value)+'</strong><small>'+label+'</small></a></div>' for key,label,value in
                  (("people","工作对话",len(i["heads"])),("tasks","登记任务",len(tasks)),("history","保存版本",len(versions)),("history","待汇总版本",len(pending))))
    key,title,body=sections[0]
    sections[0]=(key,title,body.replace('<div class="overview-grid">','<div class="stats">'+stats+'</div><div class="overview-grid">',1))
    css="""
    *{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;color:#183936;background:#f3f5f0;font:16px/1.6 system-ui,sans-serif}
    header{background:#123e39;color:white;padding:32px max(5vw,calc((100vw - 1120px)/2)) 44px}
    main,nav{max-width:1120px;margin:auto}h1{font-size:clamp(32px,5vw,58px);margin:8px 0;line-height:1.2}
    header p{margin:0;color:#cde3dc}header a{color:#dcf9e5}nav{display:flex;gap:18px;flex-wrap:wrap;padding:16px 0}
    a{color:#00664f}nav a{text-decoration:none;font-weight:600}.stats{display:grid;grid-template-columns:repeat(4,1fr);background:#fff;border:1px solid #cbd9cd;border-radius:12px}
    .stats div{padding:18px}.stats strong{display:block;font-size:32px}.stats small,time,small{color:#47675f}
    section{margin:20px 0;background:white;border:1px solid #d4dfd5;border-radius:12px;padding:22px;scroll-margin-top:15px}h2,h3{margin:0 0 12px}
    article+article,details+details{border-top:1px solid #d9e2de;margin-top:14px;padding-top:14px}.row{display:grid;grid-template-columns:minmax(100px,18%) 1fr;gap:12px;margin:5px 0}
    main{overflow-wrap:anywhere}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left;font-size:14px}td,th{padding:9px;vertical-align:top;border-bottom:1px solid #e1e7e2}
    th{color:#416259;background:#f2f6f2;white-space:nowrap}td{min-width:80px}code,.ref,time{font-family:ui-monospace,monospace}summary{cursor:pointer;font-weight:600}
    .empty{color:#62726d}.ref{font-size:.88em}footer{padding:12px 0 30px;color:#47675f}
    @media(max-width:1180px){main,nav{margin:0 4%}}@media(max-width:600px){.stats{grid-template-columns:1fr 1fr}.row{display:block}section{padding:14px}}
    """
    css+="""
    body{background:#f3f4ef}header{padding-top:26px;padding-bottom:28px}
    header .ref,header small{color:#d4f0db}header h1{font-family:Georgia,"Songti SC",serif;font-weight:600}
    .frame{max-width:1200px;margin:18px auto 0;padding:0 24px;display:grid;grid-template-columns:178px minmax(0,1fr);gap:22px}
    aside{align-self:start;position:sticky;top:12px}nav{display:grid;gap:3px;margin:0;padding:0}
    nav a{padding:7px 12px;border-radius:6px;color:#45574f}nav a.active{background:#164b40;color:white}
    .workspace{min-width:0}main{max-width:none;margin:0}.stats div+div{border-left:1px solid #e0e7df}
    .stats strong{color:#155f4c}.stats small{font-size:14px}.stats a{display:block;text-decoration:none}
    .overview-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
    .stats{margin:8px 0 16px}.goals p{white-space:pre-line}.goals,.changes,.workcard{padding:15px 0}.goals p{font-size:19px;margin:4px 0 10px}
    .focus{background:#edf4ee;border-radius:8px;padding:16px}.focus:first-child{background:#fbf1de}
    .focus p{margin:6px 0 10px}.focus strong{font-size:20px}.focus ul,.changes ul{padding-left:20px}
    .focus a,.changes a{font-size:14px}.changes{margin-top:14px}.workcard{border-top:1px solid #d6e1d8}
    .search{width:100%;font:inherit;border:1px solid #a8b8ae;color:inherit;border-radius:6px;background:white;padding:8px 10px;margin-bottom:10px}
    .search-results{background:#fff;padding:15px;border:1px solid #cedbd2;border-radius:8px}.search-results a{display:block;padding:6px}
    [hidden]{display:none!important}details:target, tr:has(:target){background:#f2f8e7}
    @media(max-width:760px){.frame{display:block;padding:0 12px}aside{position:static;margin-bottom:12px}nav{display:flex;flex-wrap:wrap;gap:3px}nav a{padding:4px 8px;font-size:14px}.overview-grid{grid-template-columns:1fr}main{margin:0}.stats div{padding:12px}}
    @media print{aside,.search,.search-results{display:none}.frame{display:block}.pane[hidden]{display:block!important}header{background:white;color:black}}
    """
    html='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(s["title"])+' · 项目总览</title><style>'+css+'</style><header><p>'+("历史总账单" if frozen else "项目工作账单")+'</p><h1>'+esc(s["title"])+'</h1><p>正式版本 '+ref(formal)+'　生成于 '+esc(generated)+'</p></header><div class="frame"><aside><nav aria-label="项目视图">'+nav+'</nav></aside><main class="workspace"><label for="q">检索项目记录</label><input id="q" class="search" type="search" placeholder="输入任务、文件、决策或版本号"><div class="search-results" aria-live="polite" hidden></div>'+''.join(body for _,_,body in sections)+'<footer>项目 '+esc(s["project"])+' · 数据截至生成时，文件内容按快照摘要索引。</footer></main></div>'
    html+="""
    <script>
    const panes=[...document.querySelectorAll(".pane")], navLinks=[...document.querySelectorAll("nav a")];
    const input=document.getElementById("q"), results=document.querySelector(".search-results");
    function show(){
      const dest=document.getElementById(location.hash.slice(1)),pane=dest?.closest(".pane")||panes[0];
      panes.forEach(p=>p.hidden=p!==pane);
      navLinks.forEach(a=>{const on=a.hash==="#"+pane.id;a.classList.toggle("active",on);if(on)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current")});
      if(dest?.tagName==="DETAILS") dest.open=true;
      input.value="";results.hidden=true;
      if(dest && dest!==pane) dest.scrollIntoView({block:"center"});
    }
    function search(){
      const term=input.value.trim().toLocaleLowerCase();results.replaceChildren();results.hidden=!term;
      if(!term)return;
      const matches=[...document.querySelectorAll("details[id]")].filter(e=>e.textContent.toLocaleLowerCase().includes(term));
      const title=document.createElement("b");title.textContent="匹配 "+matches.length+" 条版本记录";results.append(title);
      matches.forEach(e=>{const a=document.createElement("a");a.href="#"+e.id;a.textContent=e.querySelector("summary").textContent+" · "+e.id.slice(0,10);results.append(a)});
    }
    document.addEventListener("click",e=>{const a=e.target.closest("a");if(a&&a.hash&&a.hash===location.hash)show()});
    addEventListener("hashchange",show);input.addEventListener("input",search);show();
    </script></html>
    """
    page=marker+"\n"+html
    if automatic and dest.exists():
        atomic(dest,page.encode("utf-8"))
    else:
        with dest.open("x",encoding="utf-8") as f:
            f.write(page)
    return dict(html=str(dest),project=s["project"],formal=formal,versions=len(versions),pending=len(pending))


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
    c.add_argument("--html",nargs="?",const=True,help="生成账本旁的固定总览，或指定全新 HTML 路径")
    c=sub.add_parser("同步账单")
    g=c.add_mutually_exclusive_group(required=True)
    g.add_argument("--export",dest="out")
    g.add_argument("--import",dest="incoming")
    c=sub.add_parser("恢复账单")
    c.add_argument("--version",required=True)
    c.add_argument("--to",required=True)
    for cmd in ("建立账单","接入账单","刷新账单"):
        review=sub.choices[cmd].add_mutually_exclusive_group()
        review.add_argument("--brief",help="完整的项目整体说明")
        review.add_argument("--brief-review",help="复核后沿用项目说明的依据")
        sub.choices[cmd].add_argument("--brief-base",action="append",default=[],help="实际阅读的说明版本，可重复")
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
        if a.html:
            require(not a.search,"总览展示整个项目，关键词检索请单独使用 --search")
            return overview(s,d["active"],root,a.html,a.version)
        if a.version:
            r=s["records"][a.version]
            if a.version.startswith("M"):
                return dict(id=a.version,record=r,project_briefs=brief_heads(s,ancestors(s)[a.version]|{a.version}),frozen=index(s,r["versions"]))
            lineage={a.version}
            queue=[a.version]
            while queue:
                rec=s["records"][queue.pop()]
                added=set(rec["parents"]+rec["deps"])-lineage
                queue.extend(added)
                lineage.update(added)
            return dict(id=a.version,record=r,project_briefs=brief_heads(s,ancestors(s)[a.version]|{a.version}),related_tasks=index(s,lineage)["tasks"])
        if a.search:
            return {k:r for k,r in s["records"].items() if a.search.casefold() in
                    (k+encoded(r).decode()).casefold()}
        i=index(s)
        return dict(i,project_briefs=brief_heads(s),active=d["active"],master_heads=masters(s),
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
            review=brief_review(s,a) if fresh or a.history or a.brief is not None or a.brief_review else {}
            who=actor(root,a)
            history_review=review if not fresh else {"brief_review":"本次按初始项目说明归档资料"}
            if not fresh and "project_brief" in review:
                chat="C"+uuid.uuid5(uuid.UUID(s["project"][1:]),"ledger:project-brief").hex
                revision=version(s,who,chat,index(s)["heads"].get(chat,[]),[],"修订项目整体说明",{}, {},{},active=active,review=review)
                history_review={"brief_basis":[revision],"brief_review":"采用本次修订后的项目说明"}
            history=import_history(s,who,a.history,active,history_review) if a.history else {}
            if fresh:
                active=master(s,who,"初始化",review)
            coverage={}
            for row in history.values():
                kind=row["kind"]
                coverage[kind]=coverage.get(kind,0)+1
            result=dict(project=s["project"],active=active,history=history,
                        coverage=coverage,missing=[uri for uri,row in history.items()
                                                  if row["kind"]=="REFERENCE_ONLY"])
        elif a.cmd=="接入账单":
            result=attach(s,actor(root,a),a,active,brief_review(s,a))
        elif a.cmd=="刷新账单":
            require(a.authorization.strip(),"缺少用户本次授权")
            active=master(s,actor(root,a),a.authorization,brief_review(s,a))
            result=dict(active=active)
        elif a.cmd=="恢复账单":
            return restore(root,s,active,a,actor(root,a))
        elif incoming:
            before=0 if fresh else len(s["records"])
            exchange(s,incoming["ledger"])
            result=dict(added=len(s["records"])-before,conflicts=index(s)["conflicts"],
                        project_briefs=brief_heads(s),brief_conflict=len(set(brief_heads(s).values()))>1,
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
    # 未带“账单”后缀的新命令走树状账本。兼容入口保留原始参数与输出。
    args = sys.argv[1:]
    while args and args[0].split("=", 1)[0] in ("--root", "--agent", "--source", "--home"):
        args = args[1 if "=" in args[0] else 2:]
    if not args or args[0] not in ("建立账单","接入账单","刷新账单","查看账单","同步账单","恢复账单"):
        import tree
        tree.execute()
        sys.exit(0)
    try:
        print(encoded(run(parser().parse_args())).decode(),end="")
    except (ValueError, KeyError, TypeError, AttributeError, OSError, zipfile.BadZipFile, RuntimeError) as exc:
        sys.exit("账单操作未完成："+str(exc))
