import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI=Path(__file__).resolve().parents[1]/"scripts"/"ledger.py"


class ProjectBriefTest(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp=Path(d.name)
    def cmd(self,book,*args,fail=False):
        result=subprocess.run([sys.executable,CLI,"--root",self.tmp/book,*args],capture_output=True,text=True)
        self.assertEqual(result.returncode==0,not fail,result.stderr)
        if not fail:
            return json.loads(result.stdout)
    def test_required_review_and_frozen_history(self):
        self.cmd("A","建立账单","--title","只有名字",fail=True)
        self.assertFalse((self.tmp/"A/ledger.json").exists())
        m=self.cmd("A","建立账单","--brief","为编辑交付离线可读的项目报告。")["active"]
        self.cmd("A","接入账单","--note","进展",fail=True)
        self.cmd("A","接入账单","--brief","盲改",fail=True)
        v=self.cmd("A","接入账单","--brief","为编辑交付可检索、可离线阅读的项目报告。","--brief-base",m)["version"]
        now=self.cmd("A","查看账单")
        self.assertEqual(now["active"],m)
        self.assertEqual(set(now["project_briefs"]),{v})
        self.assertEqual(set(self.cmd("A","查看账单","--version",m)["project_briefs"]),{m})
        path=self.tmp/"frozen.html"
        self.cmd("A","查看账单","--html",path,"--version",m)
        self.assertNotIn("可检索、可离线",path.read_text())
        self.cmd("A","接入账单","--brief-review","本轮校对沿用既定交付范围")
        self.assertEqual(now["project_briefs"],self.cmd("A","查看账单")["project_briefs"])
    def test_parallel_descriptions_and_explicit_merge(self):
        m=self.cmd("A","建立账单","--brief","交付说明书")["active"]
        pkg=str(self.tmp/"first.zip")
        self.cmd("A","同步账单","--export",pkg)
        self.cmd("B","同步账单","--import",pkg)
        a=self.cmd("A","接入账单","--brief","交付双语说明书","--brief-base",m)["version"]
        b=self.cmd("B","接入账单","--brief","交付离线说明书","--brief-base",m)["version"]
        pkg=str(self.tmp/"second.zip")
        self.cmd("B","同步账单","--export",pkg)
        self.assertTrue(self.cmd("A","同步账单","--import",pkg)["brief_conflict"])
        self.assertEqual({a,b},set(self.cmd("A","查看账单")["project_briefs"]))
        self.cmd("A","接入账单","--brief","交付双语且可离线阅读的说明书","--brief-base",a,"--brief-base",b)
        self.assertEqual(list(self.cmd("A","查看账单")["project_briefs"].values()),["交付双语且可离线阅读的说明书"])
