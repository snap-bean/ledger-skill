import json
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

CLI=Path(__file__).resolve().parents[1]/"scripts"/"ledger.py"


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids=set()
        self.links=set()

    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        if tag=="a":
            assert a["href"].startswith("#")
            self.links.add(a["href"][1:])


class OverviewTest(unittest.TestCase):
    def test_view_scope_links_escaping_and_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            dest=Path(folder)
            book=dest/"book"
            def call(*args,ok=True):
                p=subprocess.run([sys.executable,str(CLI),"--root",str(book),*map(str,args)],
                                 capture_output=True,text=True)
                self.assertEqual(ok,p.returncode==0,p.stderr)
                if ok:
                    return json.loads(p.stdout)
            m=call("建立账单","--brief","展示进度并验证历史快照","--title","演示 <img onerror=alert(1)>")["active"]
            call("接入账单","--brief-review","本次围绕原有范围","--note","最新未汇总事项","--task","new=测试进行中")
            before={p:p.read_bytes() for p in book.rglob("*") if p.is_file()}
            live=dest/"now.html"
            historical=dest/"old.html"
            self.assertEqual(call("查看账单","--html",live)["pending"],1)
            self.assertEqual(call("查看账单","--version",m,"--html",historical)["versions"],0)
            text=live.read_text()
            self.assertIn("最新未汇总事项",text)
            self.assertIn("&lt;img",text)
            self.assertNotIn("<img",text)
            self.assertNotIn("最新未汇总事项",historical.read_text())
            page=Page()
            page.feed(text)
            self.assertFalse(page.links-page.ids)
            call("查看账单","--html",book/"report.html",ok=False)
            call("查看账单","--html",live,ok=False)
            auto=Path(call("查看账单","--html")["html"])
            self.assertEqual(str(auto),call("查看账单","--html")["html"])
            auto.write_text("用户自己的文件")
            call("查看账单","--html",ok=False)
            self.assertEqual(auto.read_text(),"用户自己的文件")
            self.assertEqual(before,{p:p.read_bytes() for p in book.rglob("*") if p.is_file()})
