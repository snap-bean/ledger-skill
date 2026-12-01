"""全程使用公开 CLI。临时目录和合成资料仅用于测试。"""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CLI=Path(__file__).resolve().parents[1]/"scripts"/"ledger.py"


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir=Path(self.tmp.name)
        self.a=self.dir/"A"
        self.b=self.dir/"B"
        self.m=self.cli(self.a,"建立账单","--title","测试项目")["active"]

    def cli(self,root,*args,fail=False):
        if args[0]=="建立账单" and not (root/"ledger.json").exists():
            args+=("--brief","测试项目需要保存可复现的工作进展、校验文件，并验证恢复。")
        elif args[0] in ("建立账单","接入账单","刷新账单"):
            args+=("--brief-review","本次测试进展符合既定交付范围")
        result=subprocess.run([sys.executable,str(CLI),"--agent",root.name,
                               "--root",str(root),*map(str,args)],capture_output=True,text=True)
        if fail:
            self.assertNotEqual(result.returncode,0)
            return result.stderr
        self.assertEqual(result.returncode,0,result.stderr)
        return json.loads(result.stdout)

    def save(self,root,*args):
        return self.cli(root,"接入账单",*args)

    def view(self,root=None,*args):
        return self.cli(root or self.a,"查看账单",*args)

    def sync(self,root,dest,name):
        archive=self.dir/name
        self.cli(root,"同步账单","--export",archive)
        return self.cli(dest,"同步账单","--import",archive)

    def test_master_authority_and_read_only(self):
        old=(self.a/"MASTER_LEDGER.md").read_bytes()
        v=self.save(self.a,"--note","已确认需求")
        self.assertIn(v["version"],self.view()["pending"])
        self.cli(self.a,"刷新账单",fail=True)
        self.cli(self.a,"刷新账单","--authorization"," ",fail=True)
        self.assertEqual(old,(self.a/"MASTER_LEDGER.md").read_bytes())
        def stamps():
            return {p:p.stat().st_mtime_ns for p in self.a.rglob("*") if p.is_file()}
        before=stamps()
        self.assertIn(v["version"],self.view(self.a,"--search","已确认需求"))
        self.assertEqual(before,stamps())
        m=self.cli(self.a,"刷新账单","--authorization","用户消息 25 要求刷新")["active"]
        self.assertEqual(self.view(self.a,"--version",m)["frozen"]["versions"],[v["version"]])
        self.assertEqual(self.view(self.a,"--version",self.m)["frozen"]["versions"],[])

    def test_handoff_conflicts_merge_and_replay(self):
        f=self.dir/"设计.md"
        f.write_text("原案")
        first=self.save(self.a,"--task","new=设计中","--file","设计.md="+str(f))
        task=next(iter(first["tasks"]))
        self.sync(self.a,self.b,"handoff.zip")
        changes=[]
        for root in (self.a,self.b):
            f.write_text(root.name)
            changes.append(self.save(root,"--base",first["version"],"--chat",first["chat"],
                               "--task",task+"="+root.name,"--file","设计.md="+str(f))["version"])
        r=self.sync(self.b,self.a,"back.zip")
        self.assertEqual(r["conflicts"]["tasks"],[task])
        self.assertEqual(set(r["conflicts"]["files"]["设计.md"]),set(changes))
        self.assertEqual(r["conflicts"]["conversations"],[first["chat"]])
        identities=[self.view(self.a,"--version",v)["record"] for v in changes]
        for k in ("device","agent"):
            self.assertNotEqual(identities[0][k],identities[1][k])
        self.assertEqual(self.cli(self.a,"同步账单","--import",self.dir/"back.zip")["added"],0)
        merged=self.save(self.a,"--chat",first["chat"],"--base",changes[0],
                         "--merge-parent",changes[1],"--task",task+"=采用 A")
        self.assertEqual(self.view()["conflicts"],dict(tasks=[],files={},conversations=[]))
        inherited=self.save(self.a,"--base",merged["version"])
        self.assertNotEqual(inherited["chat"],first["chat"])
        self.assertEqual(inherited["files"],merged["files"])
        self.assertIn(task,self.view(self.a,"--version",inherited["version"])["related_tasks"])

    def test_historical_restore_global_and_chat(self):
        f=self.dir/"file"
        f.write_bytes(b"before\x00")
        v=self.save(self.a,"--file","out/data.bin="+str(f))
        m=self.cli(self.a,"刷新账单","--authorization","用户要求刷新")["active"]
        f.write_bytes(b"after")
        later=self.save(self.a,"--base",v["version"],"--chat",v["chat"],"--file","out/data.bin="+str(f))
        for n,k in enumerate([v["version"],m]):
            dest=self.dir/str(n)
            r=self.cli(self.a,"恢复账单","--version",k,"--to",dest)
            b=r["branches"][0]
            self.assertEqual((dest/"files"/b["chat"]/"out/data.bin").read_bytes(),b"before\x00")
            restored=self.view(Path(r["book"]),"--version",b["version"])
            self.assertIn(v["version"],restored["record"]["deps"])
            if k==m:
                self.assertNotIn(later["version"],self.view(Path(r["book"]))["versions"])
            self.save(Path(r["book"]),"--base",b["version"],"--chat",b["chat"],"--note","接续")
            self.cli(self.a,"恢复账单","--version",k,"--to",dest,fail=True)
        self.assertEqual(self.view()["heads"][v["chat"]],[later["version"]])
        self.assertEqual(f.read_bytes(),b"after")

    def test_parallel_delete_edit(self):
        f=self.dir/"doc.txt"
        f.write_text("共同原稿")
        base=self.save(self.a,"--file","doc.txt="+str(f))["version"]
        self.sync(self.a,self.b,"base.zip")
        removed=self.save(self.a,"--base",base,"--drop","doc.txt")
        follow=self.save(self.a,"--chat",removed["chat"],"--base",removed["version"])
        f.write_text("另一端修改")
        edited=self.save(self.b,"--base",base,"--file","doc.txt="+str(f))
        result=self.sync(self.b,self.a,"edit.zip")
        choices=result["conflicts"]["files"]["doc.txt"]
        self.assertIsNone(choices[follow["version"]])
        self.assertEqual(choices[edited["version"]],hashlib.sha256(f.read_bytes()).hexdigest())

    def test_recursive_history_missing_cycle_and_increment(self):
        c=self.dir/"catalog.json"
        for name in ("root","older"):
            (self.dir/name).write_text(name)
        data=dict(roots=["u:root"],sources={"u:root":{"file":"root","refs":["u:older"]},
                     "u:older":{"file":"older","refs":["u:root","u:missing"]}})
        c.write_text(json.dumps(data))
        def ingest():
            return self.cli(self.a,"建立账单","--history",c)["history"]
        data["sources"]["u:root"]["artifacts"]={"资料.txt":"older","未知.txt":"absent"}
        c.write_text(json.dumps(data))
        h=ingest()
        record=self.view(self.a,"--version",h["u:root"]["version"])["record"]
        self.assertEqual(record["files"]["资料.txt"],hashlib.sha256(b"older").hexdigest())
        self.assertEqual(record["context"]["缺失成果"],["未知.txt"])
        self.assertEqual(h["u:missing"]["kind"],"REFERENCE_ONLY")
        self.assertEqual(len(h),3)
        old=h["u:missing"]
        self.assertEqual(h,ingest())
        (self.dir/"found").write_text("找到的材料")
        data["sources"]["u:missing"]={"file":"found","kind":"RECONSTRUCTED"}
        c.write_text(json.dumps(data))
        h=ingest()
        self.assertEqual(old["chat"],h["u:missing"]["chat"])
        self.assertNotEqual(old["version"],h["u:missing"]["version"])
        self.assertEqual(self.view(self.a,"--version",old["version"])["record"]["files"],{})
        self.assertEqual(h,ingest())
        self.assertEqual(self.view()["active"],self.m)

    def test_wrong_project_bad_package_and_unsafe_paths(self):
        self.cli(self.b,"建立账单")
        out=self.dir/"bad.zip"
        self.cli(self.b,"同步账单","--export",out)
        before=(self.a/"ledger.json").read_bytes()
        self.cli(self.a,"同步账单","--import",out,fail=True)
        with zipfile.ZipFile(out) as z:
            raw=json.loads(z.read("bundle.json"))
        raw["ledger"]["project"]=self.view()["project"]
        rec=next(iter(raw["ledger"]["records"].values()))
        rec["reason"]="tampered"
        body=json.dumps(raw).encode()
        with zipfile.ZipFile(out,"w") as z:
            z.writestr("bundle.json",body)
            z.writestr("SHA256",hashlib.sha256(body).hexdigest())
        self.cli(self.a,"同步账单","--import",out,fail=True)
        self.save(self.a,"--note","正常")
        checkpoint=(self.a/"ledger.json").read_bytes()
        self.cli(self.a,"接入账单","--file","../escape="+str(out),fail=True)
        self.assertEqual(checkpoint,(self.a/"ledger.json").read_bytes())
        self.assertNotEqual(before,checkpoint)

    def test_concurrent_writers_and_master_forks(self):
        first=self.save(self.a)
        def update(i):
            return self.save(self.a,"--chat",first["chat"],"--base",first["version"],"--note",str(i))
        with ThreadPoolExecutor(4) as pool:
            vs={r["version"] for r in pool.map(update,range(4))}
        self.assertEqual(set(self.view()["heads"][first["chat"]]),vs)
        self.sync(self.a,self.b,"start.zip")
        snapshots=[self.cli(root,"刷新账单","--authorization","用户授权")["active"] for root in (self.a,self.b)]
        r=self.sync(self.b,self.a,"parallel.zip")
        self.assertEqual(set(r["master_heads"]),set(snapshots))
        self.assertEqual(r["active"],snapshots[0])
        merged=self.cli(self.a,"刷新账单","--authorization","用户要求汇总双方")["active"]
        self.assertEqual(set(self.view(self.a,"--version",merged)["record"]["parents"]),set(snapshots))

if __name__=="__main__":
    unittest.main()
