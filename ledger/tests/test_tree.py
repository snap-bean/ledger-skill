"""黑盒验证五个动作。所有注册表与业务数据都在临时目录内。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

CLI = Path(__file__).resolve().parents[1]/"scripts"/"ledger.py"


class TreeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.main = self.cmd("main","建立","SPI","--goal","交付网页","--entry","index.html",
                             "--require","theme.css")
        self.cmd("main","建立","SPI/RTL","--goal","页面")
        self.cmd("main","建立","SPI/RTL/RX","--goal","接收模块")
        self.cmd("main","建立","SPI/TB","--goal","样式")

    def cmd(self, who, *args, home="local", ok=True):
        work = self.tmp/home
        work.mkdir(exist_ok=True)
        proc = subprocess.run([sys.executable, "-B", str(CLI), "--home", str(work/"directory"),
                               "--source", who, *map(str,args)], cwd=work, capture_output=True,text=True)
        if ok is None:
            return proc.returncode
        self.assertEqual(proc.returncode==0, ok, (proc.stderr,proc.stdout))
        if ok:
            return json.loads(proc.stdout)
        self.assertNotIn("Traceback",proc.stderr)
        return proc.stderr

    def data(self, name, text):
        file = self.tmp/name
        file.write_text(text,encoding="utf-8")
        return file

    def save(self, who, path, name, text, flag="--file", home="local"):
        card = self.cmd(who,"接入",path,home=home)
        file = self.data("input.txt",text)
        return self.cmd(who,"接入",path,"--base",card["base"],flag,f"{name}={file}",home=home)

    def test_tree_visibility_and_compact_entry(self):
        root = self.save("main","SPI","私有说明","上级专用"*5000,"--detail")
        self.assertNotIn("上级专用",str(root))
        self.assertEqual(self.cmd("main","查看")["projects"],["SPI"])
        self.cmd("rtl","接入","SPI/RTL")
        row = self.cmd("rx","接入","SPI/RTL/RX","--state","阻塞","--blocker","缺时序")
        self.assertLess(len(json.dumps(row,ensure_ascii=False)),1000)
        self.assertNotIn("私有说明",str(row))
        for verb in ("接入","整合","迁移","查看"):
            self.cmd("rx",verb,"SPI",ok=False)
        self.cmd("rx","查看","SPI/TB",ok=False)
        self.cmd("rx","建立","SPI/TB/X","--goal","越界",ok=False)
        self.cmd("main","建立","SPI/NEW/X","--goal","缺少父节点",ok=False)
        self.assertEqual(len(self.cmd("rtl","查看","SPI/RTL")["nodes"]),2)
        self.assertIn("缺时序",str(self.cmd("main","查看","SPI")))
        self.cmd("rx","接入","SPI/RTL/RX","--note","等待上级核对")
        delta = self.cmd("main","查看","SPI","--since",row["cursor"])
        self.assertEqual(delta["events"][0]["changes"]["note"],"等待上级核对")
        self.assertEqual(len(delta["events"]),1)

    def test_approval_per_item_and_revision(self):
        self.save("main","SPI","接口","规定使用 A","--detail")
        p = "SPI/RTL/RX"
        req = self.cmd("rx","接入",p,"--request","接口","--parent","SPI","--reason","核实时序")["request"]
        self.cmd("rx","查看",p,"--grant",req,ok=False)
        self.cmd("rx","接入",p,"--approve",req,ok=False)
        self.assertEqual(self.cmd("main","查看","SPI")["pending"][0]["id"],req)
        self.cmd("main","接入","SPI","--approve",req,"--authorization","用户同意查本版接口")
        self.assertEqual(self.cmd("rx","查看",p,"--grant",req)["text"],"规定使用 A")
        self.cmd("other","查看",p,"--grant",req,ok=False)
        self.save("main","SPI","接口","改为 B","--detail")
        self.cmd("rx","查看",p,"--grant",req,ok=False)

    def test_parallel_and_stale_content(self):
        p = "SPI/RTL"
        a = self.cmd("a","接入",p)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda i:self.cmd(str(i),"接入",p,"--note",str(i)),range(5)))
        self.assertEqual(len(self.cmd("main","查看",p)["chats"]),6)
        b = self.save("a",p,"spec.txt","版本一")
        self.cmd("2","接入",p,"--base",a["base"],"--note","错误提交","--file",
                 "spec.txt="+str(self.data("new","版本二")),ok=False)
        self.assertNotIn("错误提交",str(self.cmd("a","查看",p)))
        self.assertEqual(self.cmd("a","接入",p)["base"],b["base"])
        self.cmd("a","接入",p,"--base",b["base"],"--file","../x="+str(self.tmp/"new"),ok=False)

    def test_transfer_race_and_child_independence(self):
        self.cmd("rx","接入","SPI/RTL/RX","--state","进行中")
        self.cmd("main","接入","SPI","--todo","验收")
        ticket = self.cmd("main","迁移","SPI")["handoff"]
        self.cmd("rx","接入","SPI/RTL/RX","--note","移交期间新进展")
        def accept(who):
            return self.cmd(who,"接入","SPI",ticket,ok=None)
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(accept,("next","other")))
        self.assertEqual(sorted(outcomes),[0,1])
        new = ("next","other")[outcomes.index(0)]
        self.assertIn("验收",str(self.cmd(new,"接入","SPI")))
        self.assertIn("移交期间新进展",str(self.cmd(new,"查看","SPI")))
        self.cmd("main","接入","SPI","--note","过时",ok=False)
        self.cmd("main","迁移","SPI",ok=False)
        ticket = self.cmd("rx","迁移","SPI/RTL/RX")["handoff"]
        self.assertTrue(self.cmd("rx2","接入","SPI/RTL/RX",ticket)["owner"])
        self.cmd("rx","接入","SPI/RTL/RX",ok=False)
        self.cmd("rx2","查看","SPI",ok=False)
        self.assertTrue(self.cmd(new,"接入","SPI")["owner"])

    def test_subtree_package_and_integrity(self):
        self.save("main","SPI","private.txt","PARENT-DATA-17")
        self.save("tb","SPI/TB","other.txt","SIBLING-DATA-22")
        self.save("rx","SPI/RTL/RX","inner.txt","FIRST-REV")
        self.save("rx","SPI/RTL/RX","inner.txt","LAST-REV")
        pack = self.tmp/"rtl.zip"
        self.cmd("main","迁移","SPI/RTL","--remote",pack)
        with zipfile.ZipFile(pack) as z:
            contents = {k:z.read(k) for k in z.namelist()}
        payload = b"".join(contents.values())
        for s in (b'PARENT-DATA-17',b'SIBLING-DATA-22',b'SPI/TB'):
            self.assertNotIn(s,payload)
        self.assertIn(b'FIRST-REV',payload)
        accepted = self.cmd("away","接入",pack,home="away")
        self.assertTrue(accepted["owner"])
        self.assertEqual(accepted["project"],self.main["project"])
        self.cmd("away","查看","SPI",home="away",ok=False)
        out = self.cmd("away","整合","SPI/RTL",home="away")
        self.assertEqual(Path(out["entry"]).read_text(),"LAST-REV")
        self.cmd("away","接入",pack,home="away",ok=False)
        bad = self.tmp/"bad.zip"
        with zipfile.ZipFile(bad,"w") as z:
            for k,body in contents.items():
                z.writestr(k,body+b"x" if k=="records.json" else body)
        self.cmd("third","接入",bad,home="third",ok=False)
        self.assertEqual(self.cmd("third","查看",home="third")["projects"],[])

    def test_integration_and_full_transfer(self):
        page = '<link rel="stylesheet" href="theme.css"><h1>成果</h1>'
        self.save("rx","SPI/RTL/RX","index.html",page)
        out = self.tmp/"result"
        self.cmd("main","整合","SPI","--out",out,ok=False)
        self.assertFalse(out.exists())
        css = self.save("tb","SPI/TB","theme.css","h1 {color: blue}")
        self.cmd("rx","整合","SPI/RTL/RX","--out",out,ok=False)
        built = self.cmd("main","整合","SPI","--out",out)
        self.assertEqual(Path(built["entry"]).read_text(),page)
        self.assertEqual((Path(built["entry"]).parent/"theme.css").read_text(),"h1 {color: blue}")
        pack = self.tmp/"all.zip"
        self.cmd("main","迁移","SPI","--remote",pack)
        self.cmd("away","接入",pack,home="away")
        self.assertEqual(self.cmd("away","整合","SPI",home="away")["files"],2)
        self.save("rtl","SPI/RTL","theme.css","h1 {color: red}")
        self.assertIn("同路径",self.cmd("main","整合","SPI",ok=False))
        picked = self.cmd("main","整合","SPI","--pick","theme.css="+css["base"])
        self.assertEqual((Path(picked["entry"]).parent/"theme.css").read_text(),"h1 {color: blue}")
        self.cmd("main","整合","SPI","--out",out,ok=False)
        self.assertEqual(Path(built["entry"]).read_text(),page)

    def test_local_reference_and_history(self):
        p = "SPI/TB"
        first = self.save("tb",p,"index.html",'<img src="missing.jpg">')
        self.assertIn("缺少引用",self.cmd("tb","整合",p,ok=False))
        self.save("tb",p,"missing.jpg","data")
        result = self.cmd("tb","整合",p)
        self.assertEqual(result["checked"],2)
        version = self.cmd("tb","查看",p,"--version",first["base"])
        self.assertEqual(version["payload"]["items"][0]["name"],"index.html")
        self.assertEqual(len(self.cmd("tb","查看",p,"--items")["items"]),2)
        self.assertEqual(self.cmd("tb","查看",p,"--history")["events"][0]["action"],"建立")

    def test_legacy_read_only_conversion(self):
        old = self.tmp/"old"
        def legacy(*args):
            return json.loads(subprocess.check_output([sys.executable,"-B",CLI,"--root",old,*args]))
        project = legacy("建立账单","--brief","原始说明")["project"]
        source = self.data("readme.txt","交付正文")
        old_chat = legacy("接入账单","--brief-review","符合说明","--note","旧对话",
                          "--file",f"readme.txt={source}")["chat"]
        before = {p:p.read_bytes() for p in old.rglob("*") if p.is_file()}
        converted = self.cmd("new","接入","旧项目","--legacy",old)
        self.assertEqual(converted["project"],project)
        self.assertNotIn("旧项目/"+old_chat,converted["children"])
        self.assertEqual(len(self.cmd("new","查看","旧项目")["nodes"]),1)
        archive = self.cmd("new","查看","旧项目","--threads")["history"][0]
        self.assertEqual((archive["chat"],archive["role"],archive["generation"]),(old_chat,"补",0))
        self.cmd("new","接入","旧项目/"+old_chat,ok=False)
        self.assertEqual({p:p.read_bytes() for p in old.rglob("*") if p.is_file()},before)
        saved = self.tmp/"saved.json"
        self.cmd("new","查看","旧项目","--archive","ledger.json","--save-as",saved)
        self.assertEqual(saved.read_bytes(),before[old/"ledger.json"])
        self.cmd("new","查看","旧项目","--archive","ledger.json","--save-as",saved,ok=False)
        built = self.cmd("new","整合","旧项目")
        self.assertEqual(Path(built["entry"]).read_text(),"交付正文")
        self.assertEqual(built["files"],1)

    def test_emergency_migration_needs_fresh_consent_and_epoch(self):
        self.cmd("main","接入","SPI","--note","本周待整合")
        self.cmd("rx","接入","SPI/RTL/RX")
        epoch = str(self.cmd("new","查看","SPI")["nodes"][0]["epoch"])
        self.cmd("new","迁移","SPI","--recover",epoch,ok=False)
        args = ("迁移","SPI","--recover",epoch,"--authorization","请把主干迁到这次新对话")
        self.cmd("rx",*args,ok=False)
        self.assertIn("本周待整合",str(self.cmd("new",*args)))
        self.cmd("another",*args,ok=False)
        self.cmd("main","接入","SPI",ok=False)
        self.assertTrue(self.cmd("rx","接入","SPI/RTL/RX")["owner"])
