"""按公共 CLI 验证可逆历史及并行、接续、迁移边界。"""
from pathlib import Path
import sqlite3
import unittest
import test_tree


class HistoryTest(unittest.TestCase):
    setUp = test_tree.TreeTest.setUp
    cmd = test_tree.TreeTest.cmd
    save = test_tree.TreeTest.save
    data = test_tree.TreeTest.data
    branch = "SPI/RTL"
    leaf = "SPI/RTL/RX"

    def rollback(self, who, p, at, home="local"):
        check = self.cmd(who,"查看",p,"--at",at,home=home)
        return self.cmd(who,"接入",p,"--rollback",at,"--expect",check["expect"],
                        "--authorization","用户要求回到指定阶段",home=home)

    def read(self, who, p, *opts, home="local"):
        result = self.cmd(who,"整合",p,*opts,home=home)
        return Path(result["entry"]).read_bytes()

    def test_rollback_undo_and_historical_build(self):
        p = self.leaf
        self.save("rx",p,"rx.txt","初版")
        self.save("rx",p,"接口","16 位","--detail")
        self.cmd("rx","接入",p,"--note","验证初版","--state","进行中","--todo","仿真")
        mark = self.cmd("main","接入",self.branch,"--stage","联调前")["version"]
        self.cmd("main","接入",self.branch,"--stage","联调前",ok=False)
        self.save("rx",p,"接口","32 位","--detail")
        base = self.save("rx",p,"rx.txt","修改稿")["base"]
        self.cmd("rx","接入",p,"--base",base,"--goal","新目标","--state","已完成","--todo","")
        self.save("tb","SPI/TB","other.txt","同级不动")
        before = self.cmd("main","查看",self.branch)
        self.assertEqual(self.read("main",self.branch,"--at","联调前"),"初版".encode())
        self.assertEqual(self.cmd("main","查看",self.branch),before)
        self.assertEqual(self.cmd("main","查看",self.branch,"--stages")["events"][0]["version"],mark)
        diff = self.cmd("main","查看",self.branch,"--at",mark)
        self.assertEqual(diff["changes"][0]["path"],p)
        self.assertEqual(len(diff["changes"][0]["items"]),2)
        back = self.rollback("main",self.branch,"联调前")
        self.assertEqual(self.read("main",self.branch),"初版".encode())
        self.assertEqual(self.cmd("rx","查看",p,"--detail","接口")["text"],"16 位")
        self.assertEqual(self.cmd("rx","接入",p)["goal"],"接收模块")
        self.assertEqual(self.cmd("rx","查看",p)["chats"][0]["todo"],"仿真")
        self.assertEqual(self.read("tb","SPI/TB"),"同级不动".encode())
        again = self.rollback("main",self.branch,back["undo"])
        self.assertEqual(self.read("main",self.branch),"修改稿".encode())
        self.assertEqual(self.cmd("rx","接入",p)["goal"],"新目标")
        self.assertEqual(self.read("main",self.branch,"--at",again["undo"]),"初版".encode())
        self.assertEqual(self.cmd("main","查看",self.branch,"--at",again["version"])["changes"],[])

    def test_stale_preview_and_authority(self):
        p = self.leaf
        v = self.save("rx",p,"x","旧")["version"]
        self.save("rx",p,"x","新")
        self.cmd("peer","接入",p)
        draft = self.cmd("rx","查看",p,"--at",v)
        args = ("接入",p,"--rollback",v,"--expect",draft["expect"])
        self.cmd("peer",*args,"--authorization","无管理权",ok=False)
        self.cmd("rx",*args,ok=False)
        self.cmd("rx","查看",p,"--at",self.main["version"],ok=False)
        self.cmd("peer","接入",p,"--note","预览后并行提交")
        self.cmd("rx",*args,"--authorization","回退",ok=False)
        self.assertEqual(self.read("rx",p),"新".encode())
        self.assertIn("预览后并行提交",str(self.cmd("rx","查看",p)))
        self.assertNotIn("回退前",str(self.cmd("rx","查看",p,"--history")))

    def test_archive_scope_and_migration(self):
        p = self.branch
        self.save("rx",self.leaf,"x","早期")
        self.cmd("main","接入",p,"--stage","试验前")
        later = p+"/新模块"
        self.cmd("main","建立",later,"--goal","新增交付","--require","new.txt")
        base = self.save("late",later,"new.txt","新增")["base"]
        back = self.rollback("main",p,"试验前")
        self.assertNotIn(later,str(self.cmd("main","查看",p)))
        self.cmd("late","接入",later,"--note","旧会话",ok=False)
        self.cmd("main","建立",later,"--goal","不能覆盖",ok=False)
        self.assertEqual(self.read("main",p),"早期".encode())
        z = self.tmp/"archive.zip"
        self.cmd("main","迁移",p,"--remote",z)
        self.cmd("away","接入",z,home="remote")
        self.assertEqual(self.read("away",p,home="remote"),"早期".encode())
        self.rollback("away",p,back["undo"],home="remote")
        self.assertEqual(self.read("away",later,home="remote"),"新增".encode())
        self.cmd("late","接入",later,"--base",base,"--note","过期",home="remote",ok=False)
        self.assertNotIn(later,str(self.cmd("main","查看",p)))

    def test_drop_and_roll_forward(self):
        p = self.leaf
        ref = self.save("rx",p,"a","文件一")
        file = self.data("replacement","文件二")
        replaced = self.cmd("rx","接入",p,"--drop","a","--file","b="+str(file),"--base",ref["base"])
        self.rollback("rx",p,ref["base"])
        self.assertEqual(self.read("rx",p),"文件一".encode())
        self.rollback("rx",p,replaced["version"])
        self.assertEqual(self.read("rx",p),"文件二".encode())
        self.assertEqual([r["name"] for r in self.cmd("rx","查看",p,"--items")["items"]],["b"])

    def test_handoff_preserves_current_owner_and_version_fence(self):
        p = self.leaf
        self.cmd("old","接入",p,"--todo","原待办","--state","进行中")
        self.cmd("old","接入",p,"--stage","首轮")
        self.cmd("old","接入",p,"--todo","新待办")
        h = self.cmd("old","迁移",p)["handoff"]
        previous = self.cmd("new","接入",p,h)["base"]
        self.rollback("new",p,"首轮")
        self.cmd("old","接入",p,ok=False)
        self.cmd("new","接入",p,"--base",previous,"--note","过期",ok=False)
        self.cmd("new","接入",p,"--note","漏基线",ok=False)
        card = self.cmd("new","接入",p)
        self.assertTrue(card["owner"])
        self.assertEqual(card["recent"][0]["todo"],"原待办")
        self.assertEqual(card["last"]["action"],"回退完成")
        self.cmd("new","接入",p,"--base",card["base"],"--note","核对后继续")

    def test_new_session_and_distinct_databases(self):
        p = self.leaf
        self.cmd("rx","接入",p,"--note","最近工作","--todo","继续仿真")
        for who in ("a","b","c","d"):
            self.cmd(who,"接入",p)
        self.save("rx",p,"current.txt","之后只保存文件")
        card = self.cmd("new","接入",p)
        self.assertEqual(card["recent"][0]["todo"],"继续仿真")
        self.assertEqual(card["last"]["item_count"],1)
        other = self.cmd("different","建立","SPI","--goal","同名的另一项目",home="other")
        self.assertNotEqual(self.main["project"],other["project"])
        db = Path(self.main["directory"])/"ledger.sqlite3"
        db.write_bytes((Path(other["directory"])/"ledger.sqlite3").read_bytes())
        self.assertIn("身份不符",self.cmd("main","查看","SPI",ok=False))

    def test_corrupt_old_blob_rolls_back_whole_transaction(self):
        p = self.branch
        self.save("rtl",p,"a","A")
        self.save("rx",self.leaf,"b","B")
        self.cmd("rtl","接入",p,"--stage","双文件")
        self.save("rtl",p,"a","AA")
        self.save("rx",self.leaf,"b","BB")
        db = sqlite3.connect(Path(self.main["directory"])/"ledger.sqlite3")
        with db:
            db.execute("UPDATE blobs SET data=? WHERE data=?",(b"x",b"B"))
        db.close()
        before = self.cmd("rtl","查看",p,"--history")
        check = self.cmd("rtl","查看",p,"--at","双文件")
        self.cmd("rtl","接入",p,"--rollback","双文件","--expect",check["expect"],
                 "--authorization","授权回退",ok=False)
        self.assertEqual(self.cmd("rtl","查看",p,"--history"),before)
        out = self.cmd("rtl","整合",p,"--entry","a")
        self.assertEqual(Path(out["entry"]).read_bytes(),b"AA")

    def test_old_item_reads_and_approval_is_not_restored(self):
        p = self.branch
        self.save("rtl",p,"接口","约定一","--detail")
        self.save("rtl",p,"artifact.txt","初稿")
        self.cmd("rtl","接入",p,"--stage","评审")
        request = self.cmd("rx","接入",self.leaf,"--parent",p,"--request","接口","--reason","核对位宽")["request"]
        self.cmd("rtl","接入",p,"--approve",request,"--authorization","批准读取当时的约定")
        self.assertEqual(self.cmd("rx","查看",self.leaf,"--grant",request)["text"],"约定一")
        self.save("rtl",p,"接口","约定二","--detail")
        self.save("rtl",p,"artifact.txt","终稿")
        saved = self.tmp/"draft"
        self.cmd("rtl","查看",p,"--at","评审","--file","artifact.txt","--save-as",saved)
        self.assertEqual(saved.read_text(),"初稿")
        self.assertEqual(self.cmd("rtl","查看",p,"--detail","接口","--at","评审")["text"],"约定一")
        self.assertEqual(self.cmd("rtl","查看",p,"--detail","接口")["text"],"约定二")
        self.rollback("rtl",p,"评审")
        self.cmd("rx","查看",self.leaf,"--grant",request,ok=False)

    def test_rc1_is_read_only_and_migration_keeps_history(self):
        import json
        root = Path(self.main["directory"])
        before = self.save("main","SPI","hello.txt","old")["version"]
        self.save("main","SPI","hello.txt","new")
        db = sqlite3.connect(root/"ledger.sqlite3")
        with db:
            db.execute("DROP TABLE identity")
        db.close()
        file = root/"INDEX.json"
        meta = json.loads(file.read_text())
        self.assertEqual(meta["format"],3)
        meta["format"] = 2
        meta.pop("node")
        file.write_text(json.dumps(meta))
        self.cmd("main","接入","SPI","--note","禁止直接改写",ok=False)
        pack = self.tmp/"upgrade.zip"
        self.cmd("main","迁移","SPI","--remote",pack)
        copied = self.cmd("new","接入",pack,home="new")
        self.assertEqual(json.loads((Path(copied["directory"])/"INDEX.json").read_text())["format"],3)
        self.rollback("new","SPI",before,home="new")
        dest = self.tmp/"old-file"
        self.cmd("new","查看","SPI","--file","hello.txt","--save-as",dest,home="new")
        self.assertEqual(dest.read_text(),"old")
        self.assertEqual(json.loads(file.read_text())["format"],2)
