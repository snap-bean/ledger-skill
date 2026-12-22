"""对话命名、交接和补充成果的端到端回归。宿主回执用合成 ID 模拟。"""
import json
import unittest
import zipfile
from pathlib import Path

import test_tree


A = "11111111-aaaa-4aaa-8aaa-111111111111"
B = "22222222-bbbb-4bbb-8bbb-222222222222"
C = "33333333-cccc-4ccc-8ccc-333333333333"
P = "SPI/RTL/RX"


class ConversationTest(unittest.TestCase):
    setUp = test_tree.TreeTest.setUp
    cmd = test_tree.TreeTest.cmd
    data = test_tree.TreeTest.data
    save = test_tree.TreeTest.save

    def test_title_receipt_and_manual_override(self):
        row = self.cmd(A,"建立","新项目","--goal","演示","--topic","工程总览")
        self.assertEqual(row["title"],"【L1·主·01】新项目｜工程总览")
        self.assertEqual(row["rename"][0]["threadId"],A)
        self.cmd(A,"接入","新项目","--confirm-title",row["title"],ok=False)
        self.cmd(A,"接入","新项目","--confirm-title",row["title"],"--original-title","原来的标题")
        self.assertNotIn("rename",self.cmd(A,"接入","新项目"))
        changed = self.cmd(A,"接入","新项目","--topic","交付总览")
        self.assertEqual(changed["rename"][0]["lastApplied"],row["title"])
        self.cmd(A,"接入","新项目","--confirm-title",row["title"],ok=False)
        self.cmd(A,"接入","新项目","--auto-title","off")
        self.assertNotIn("rename",self.cmd(A,"接入","新项目","--topic","构建"))
        self.assertEqual(self.cmd(A,"查看","新项目","--titles")["rename"],[])
        self.assertEqual(self.cmd(A,"接入","新项目","--auto-title","on")["rename"][0]["title"],
                         "【L1·主·01】新项目｜构建")

    def test_handoff_chain_both_titles_and_recovery(self):
        first = self.cmd(A,"接入",P,"--topic","评审")
        self.assertEqual(first["title"],"【L3·主·01】SPI/RTL/RX｜评审")
        token = self.cmd(A,"迁移",P)["handoff"]
        self.assertEqual(self.cmd(A,"接入",P)["role"],"主")
        second = self.cmd(B,"接入",P,token,"--topic","联调")
        self.assertEqual([r["threadId"] for r in second["rename"]],[B,A])
        self.assertIn("补·01",second["rename"][1]["title"])
        third = self.cmd(C,"迁移",P,"--recover","2","--authorization","用户指定这次接管")
        self.assertIn("主·03",third["title"])
        people = {r["chat"]:r for r in self.cmd(C,"查看",P,"--threads")["threads"]}
        middle = people[second["chat"]]
        self.assertEqual((middle["previous"],middle["successor"],len(middle["transfers"])),
                         (first["chat"],third["chat"],2))
        self.assertEqual(people[first["chat"]]["role"],"补")
        self.cmd(A,"查看","SPI",ok=False)
        self.cmd(A,"查看",P,"--titles",ok=False)
        self.cmd(A,"接入",P,"--state","进行中",ok=False)
        self.assertEqual(self.cmd(A,"接入",P,"--supplement")["role"],"补")

    def test_role_changes_authority_stop_and_resume(self):
        owner = self.cmd(A,"接入",P)
        collab = self.cmd(B,"接入",P)
        self.assertEqual(collab["role"],"协")
        args = ("接入",P,"--target",collab["chat"],"--role")
        self.cmd(B,*args,"补","--authorization","切换",ok=False)
        self.cmd(A,*args,"停",ok=False)
        self.cmd(A,"接入",P,"--target",owner["chat"],"--role","停","--authorization","停用",ok=False)
        self.assertIn("停·01",self.cmd(A,*args,"停","--authorization","停用")["rename"][0]["title"])
        self.cmd(B,"接入",P,"--supplement",ok=False)
        self.cmd(B,"接入",P,"--stage","不允许",ok=False)
        self.cmd(B,"查看",P)
        self.cmd(A,*args,"补","--authorization","仅作补充")
        self.cmd(B,"接入",P,"--supplement")
        self.cmd(A,*args,"协","--authorization","恢复并行")
        self.assertEqual(self.cmd(B,"接入",P,"--note","继续")["role"],"协")
        self.assertEqual(sum(r["action"]=="角色" for r in self.cmd(A,"查看",P,"--history")["events"]),3)

    def test_review_accept_and_snapshot(self):
        original = self.save(A,P,"页面.txt","原件")
        self.cmd(A,"接入",P,"--stage","初版")
        self.cmd(B,"接入",P,"--supplement","--topic","补图")
        self.cmd(B,"接入",P,"--base",original["base"],"--note","越权",ok=False)
        edit = self.data("edit","候选")
        answer = self.cmd(B,"接入",P,"--supplement","--base",original["base"],
                          "--file","页面.txt="+str(edit),"--detail","依据="+str(edit),"--note","请求复核")
        v = answer["candidate"]
        self.assertEqual(original["base"],answer["base"])
        self.assertEqual(self.cmd(A,"查看",P)["candidate_count"],1)
        self.assertEqual(Path(self.cmd(A,"整合",P)["entry"]).read_text(),"原件")
        self.assertEqual(self.cmd(A,"查看",P,"--proposal",v,"--detail","依据")["text"],"候选")
        saved = self.tmp/"拟稿"
        self.cmd(A,"查看",P,"--proposal",v,"--file","页面.txt","--save-as",saved)
        self.assertEqual(saved.read_text(),"候选")
        args = ("接入",P,"--accept",v,"--base",original["base"])
        self.cmd(A,*args,ok=False)
        self.cmd(B,*args,"--authorization","尝试自批",ok=False)
        self.cmd(A,*args,"--authorization","采用修订")
        self.assertEqual(self.cmd(A,"查看",P,"--candidates")["candidates"],[])
        self.assertEqual(Path(self.cmd(A,"整合",P)["entry"]).read_text(),"候选")
        preview = self.cmd(A,"查看",P,"--at","初版")
        self.cmd(A,"接入",P,"--rollback","初版","--expect",preview["expect"],"--authorization","回初版")
        self.assertEqual(Path(self.cmd(A,"整合",P)["entry"]).read_text(),"原件")
        self.cmd(B,"接入",P,ok=False)

    def test_stale_proposal_and_rejection(self):
        base = self.cmd(A,"接入",P)["base"]
        v = self.cmd(B,"接入",P,"--supplement","--base",base,"--note","考虑新方案")["candidate"]
        latest = self.save(A,P,"页面.txt","新版本")["base"]
        self.cmd(A,"接入",P,"--accept",v,"--authorization","同意","--base",latest,ok=False)
        self.cmd(A,"接入",P,"--reject",v,"--authorization","退回","--base",latest)
        self.assertEqual(self.cmd(A,"查看",P)["candidate_count"],0)
        self.cmd(A,"接入",P,"--reject",v,"--authorization","退回","--base",latest,ok=False)

    def test_readonly_and_single_local_binding(self):
        before = (self.tmp/"local/SPI.ledger/ledger.sqlite3").read_bytes()
        self.cmd(A,"查看","SPI","--threads")
        self.assertEqual(before,(self.tmp/"local/SPI.ledger/ledger.sqlite3").read_bytes())
        self.assertNotIn("rename",self.cmd("main","接入","SPI"))
        self.cmd(A,"接入","SPI/RTL")
        self.assertNotIn("rename",self.cmd(A,"接入",P))
        self.cmd(A,"接入",P,"--auto-title","on")
        self.assertNotIn("rename",self.cmd(A,"接入","SPI/RTL"))
        self.assertEqual(len(self.cmd(A,"查看","SPI/RTL","--titles")["rename"]),1)

    def test_remote_preserves_candidate_without_local_titles(self):
        initial = self.cmd(A,"接入",P)
        self.cmd(A,"接入",P,"--confirm-title",initial["title"],"--original-title","PRIVATE-ORIGINAL")
        proposal = self.cmd(B,"接入",P,"--supplement","--base",initial["base"],
                            "--detail","说明="+str(self.data("draft","远程复核")))["candidate"]
        dest = self.tmp/"copy.zip"
        self.cmd(A,"迁移",P,"--remote",dest)
        with zipfile.ZipFile(dest) as z:
            raw = z.read("records.json").decode()
            for name in (A,B,"PRIVATE-ORIGINAL","local_titles"):
                self.assertNotIn(name,raw)
            self.assertEqual(json.loads(z.read("INDEX.json"))["format"],4)
        remote = self.cmd(C,"接入",dest,home="away")
        self.assertEqual([r["threadId"] for r in remote["rename"]],[C])
        self.assertEqual(self.cmd(C,"查看",P,"--proposal",proposal,"--detail","说明",home="away")["text"],
                         "远程复核")

    def test_parent_handoff_keeps_independent_child_owner(self):
        self.cmd(A,"接入","SPI/RTL")
        self.cmd(A,"接入",P)
        token = self.cmd(A,"迁移","SPI/RTL")["handoff"]
        self.cmd(B,"接入","SPI/RTL",token)
        self.cmd(A,"接入","SPI/RTL",ok=False)
        self.assertTrue(self.cmd(A,"接入",P,"--note","子模块继续")["owner"])
        self.assertIn("handoff",self.cmd(A,"迁移",P))
        self.cmd(A,"接入","SPI/RTL","--supplement","--state","阻塞",ok=False)

    def test_verified_historical_id_reopens_as_supplement_only(self):
        import sqlite3
        # 模拟本机已核实的旧版映射，不把原宿主定位写入项目事件。
        self.cmd(A,"接入","SPI/RTL")
        db = sqlite3.connect(self.tmp/"local/SPI.ledger/ledger.sqlite3")
        self.addCleanup(db.close)
        old = "C"+"a"*32
        path = "SPI/"+old
        with db:
            db.execute("INSERT INTO nodes VALUES(?,?,?,NULL,1,NULL,'','[]')",(path,"N"+"a"*32,"历史资料"))
            db.execute("INSERT INTO chats VALUES(?,?,'待归类','','','','',0)",(path,old))
            db.execute("INSERT INTO events(version,path,chat,time,action,payload) VALUES(?,?,?,'','接入旧版','{}')",
                       ("V"+"a"*32,path,old))
            db.execute("INSERT INTO local_titles VALUES(?,?,?,?,?,0,?)",(path,old,B,"原名","旧标题","文档"))
        self.cmd(B,"迁移","SPI","--recover","1","--authorization","尝试应急接管",ok=False)
        card = self.cmd(B,"接入",P)
        self.assertEqual(card["role"],"补")
        self.assertFalse(card["owner"])
        self.assertEqual(card["rename"][0]["lastApplied"],"旧标题")
        self.assertEqual(card["title"],"【L3·补·01】SPI/RTL/RX｜文档")
        self.cmd(B,"接入",P,"--stage","越权",ok=False)
        self.cmd(B,"接入",P,"--goal","新目标","--base",card["base"],ok=False)
        self.assertTrue(self.cmd(C,"接入",P)["owner"])
        answer = self.cmd(B,"接入",P,"--note","待确认","--base",card["base"])
        self.assertTrue(answer["submitted"])
        self.assertEqual(self.cmd(C,"查看",P)["candidate_count"],1)
        self.assertEqual(self.cmd(C,"查看",P)["node"],self.cmd(B,"查看",P)["node"])
        self.cmd(B,"查看","SPI",ok=False)
        self.cmd(C,"接入",P,"--target",card["chat"],"--role","协","--authorization","恢复正式协作")
        self.assertEqual(self.cmd(B,"接入",P)["role"],"协")
