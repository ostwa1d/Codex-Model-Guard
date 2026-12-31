"""Model Guard 1.3.1 offline acceptance and regression checks. No Codex turns."""
import ast
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import uuid

ROOT=Path(__file__).resolve().parents[1]
P=Path(os.environ.get("MG_VERIFY_PLUGIN") or ROOT/"plugins/codex-model-guard")
N=P/"runtime/codex-nerfed-win"
S=P/"runtime/codex-model-guard/scripts"
sys.path[:0]=[str(N),str(S),str(P/"scripts")]
import guard as g
import dashboard_server as panel
import codex_appserver as app
import modeltrace_core as core
import nerfed_win as nerf
import bridge


real_probe=g.probe


class Quality(unittest.TestCase):
    def setUp(self):
        self.job=dict(id=str(uuid.uuid4()),turn=str(uuid.uuid4()),model="gpt-6.3-astra",provider="local",name="仿真")
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home=Path(folder.name)
        mock=patch.multiple(g,ROOT=home,PREFS=home/"settings.json",NOTICES=home/"notices",
                            discover=lambda *_:{self.job["id"]:self.job},recent_jobs=lambda *_:{},
                            probe=unittest.mock.Mock(side_effect=AssertionError("unexpected probe")))
        mock.start()
        self.addCleanup(mock.stop)
        g.save(home/"enabled.json",{"generation":"new"})

    def test_sources(self):
        for file in P.rglob("*.py"):
            ast.parse(file.read_text(encoding="utf-8-sig"))
        for file in P.rglob("*.json"):
            json.loads(file.read_bytes())
        self.assertNotIn("hooks",json.loads((P/".codex-plugin/plugin.json").read_bytes()))
        self.assertTrue((N/"bank/LICENSE-ModelTrace.txt").is_file())
        self.assertTrue((N/"LICENSE").is_file())

    def test_bank(self):
        meta=core.load_bank(N/"bank/unified_bank.json")
        raw=json.loads((N/"bank/unified_bank.json").read_bytes())
        self.assertEqual(raw["built_at"],meta["bank_built_at"])
        self.assertEqual(meta["models"],[r["id"] for r in raw["models"]])
        self.assertEqual(len(set(meta["models"])),23)
        self.assertIn("gpt-6.3-astra",meta["models"])
        self.assertIn("gpt-6.2-sol",meta["models"])
        self.assertEqual(raw["method"]["range"],[1,355])
        self.assertEqual(raw["recommended_queries"],3)
        with patch.object(core,"ENGINE_SHA","bad"):
            with self.assertRaises(ValueError):
                core.load_bank(N/"bank/unified_bank.json")

    def test_attribution(self):
        for name, digest in {
            "LICENSE": "5de678f55ef08d282c12bf252f69b21b7c94ac4e120f75a8f2762049fae16aca",
            "LICENSE-is-gpt-nerfed.txt": "3d8061c227dc21ff4636e701a54f98b695185bdf089c6611644a6739f5fdbaf5",
            "bank/LICENSE-ModelTrace.txt": "238afb57e498990742f84b9ce6167b4e256ac06104a9938ce953bc41c14bea51",
        }.items():
            self.assertEqual(hashlib.sha256((N/name).read_bytes()).hexdigest(),digest)
        for file in (P/"LICENSE", N/"LICENSE-Model-Guard.txt", S.parent/"LICENSE"):
            self.assertEqual(file.read_bytes(),(ROOT/"LICENSE").read_bytes())
        notes=(N/"THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for project in ("kiyoakii","xqy2006","tanis90","hanlinwenyuan","rcell233"):
            self.assertIn(project,notes)
        for path in (N/"THIRD_PARTY_NOTICES.md",N/"LICENSE-is-gpt-nerfed.txt",N/"bank/LICENSE-ModelTrace.txt"):
            self.assertIn(path.name,(P/"scripts/service.ps1").read_text(encoding="utf-8"))

    def test_closest_model(self):
        rows=[dict(model=m,probability=p) for m,p in
              [("gpt-6-sol",.26),("gpt-6.2-sol",.28),("gpt-6.3-astra",.05),("gpt-6-luna",.36)]]
        raw=dict(record=dict(thread=self.job),assess=dict(top="outdated",p_top=.99),
                 analysis=dict(results=rows,used_outputs=2,unknown_probability=.05))
        def evaluate():
            return g.classify(raw,self.job["id"],self.job["model"])
        result=evaluate()
        self.assertEqual((result["action"],result["top"],result["p"]),("IN_FAMILY","gpt-6-luna",.36))
        self.assertAlmostEqual(result["sol"],.54)
        for row in rows:
            row["probability"]*=.1
        raw["analysis"]["unknown_probability"]=.905
        result=evaluate()
        self.assertEqual(result["action"],"OUTSIDE")
        report=bridge.result(panel.project(result))
        self.assertEqual(report["库内最像"],"gpt-6-luna")
        self.assertIn("库外",report["提示"])
        raw["analysis"]["used_outputs"]=0
        self.assertNotIn("top",evaluate())
        stale=panel.project(dict(result,action="UNKNOWN",reason="NO_SAMPLE"))
        self.assertFalse({"top","p","sol","astra","unknown"}.intersection(stale))
        self.assertNotIn("库内最像",bridge.result(stale))

    def test_probe_limits(self):
        options=app.fork_params(dict(id="example",model="test",modelProvider="example",cwd="."),"turn")
        self.assertTrue(options["ephemeral"])
        self.assertEqual(options["sandbox"],"read-only")
        self.assertEqual(options["approvalPolicy"],"untrusted")
        self.assertFalse(hasattr(app,"trust_hooks"))
        with patch.dict(os.environ,{"HTTPS_PROXY":"configured"},clear=True):
            nerf.configure_probe_proxy(None,False)
            self.assertEqual(os.environ["HTTPS_PROXY"],"configured")
            nerf.configure_probe_proxy("explicit",False)
            self.assertEqual(os.environ["HTTP_PROXY"],"explicit")
            nerf.configure_probe_proxy(None,True)
            self.assertNotIn("HTTPS_PROXY",os.environ)
            self.assertNotIn("HTTP_PROXY",os.environ)

    def test_prompts(self):
        for seed in range(250):
            tasks=list(app.question_set(random.Random(seed),("zh","en"),3))
            self.assertEqual(len(set((l,v) for l,v,c in tasks)),3)
            self.assertEqual({l for l,v,c in tasks},{"zh","en"})
            for lang,v,count in tasks:
                text=app.fork_prompt(lang,count,v)
                self.assertIn(str(count),text)
                self.assertIn("355",text)
                self.assertIn("JSON",text)
                self.assertNotIn("{n}",text)
                self.assertTrue(292<=count<=332)

    def test_score_batches(self):
        meta=core.load_bank(N/"bank/unified_bank.json")
        rng=random.Random(599)
        samples=[dict(text=json.dumps([rng.randrange(1,356) for _ in range(k)]),expected_count=k) for k in (292,325,332)]
        for size in (1,2,3):
            result=core.analyze_global_outputs(samples[:size],meta)
            self.assertEqual(result["used_outputs"],size)
            self.assertEqual(len(result["results"]),23)
            self.assertAlmostEqual(math.fsum(r["probability"] for r in result["results"])+result["unknown_probability"],1,places=7)
            self.assertTrue(g.family_scores(result))
            self.assertEqual(result["bank_built_at"],meta["bank_built_at"])
        with self.assertRaisesRegex(ValueError,"NO_SAMPLE"):
            core.analyze_global_outputs([dict(text="no",expected_count=325)],meta)

    def test_unknown_and_boundary(self):
        def scores(a,b,unknown):
            return g.family_scores(dict(results=[dict(model=m,probability=p) for m,p in
                  [("gpt-6-sol",a/2),("gpt-6.2-sol",a/2),("gpt-6.3-astra",b),("gpt-5.6-luna",1-a-b-unknown)]],
                  used_outputs=3,unknown_probability=unknown))
        for a,b,u,v in [(.5,.2,.1,"IN_FAMILY"),(.3,.5,.1,"IN_FAMILY"),(.31,.41,.19,"OUTSIDE"),
                         (.499999,.00001,.48,"OUTSIDE"),(.0,.0,1.0,"OUTSIDE")]:
            raw=scores(a,b,u)
            self.assertEqual(g.family_action(raw),v)
            self.assertAlmostEqual(raw["sol"],a)
            self.assertAlmostEqual(raw["astra"],b)
        self.assertFalse(scores(.1,.1,-.01))
        self.assertFalse(scores(.1,.1,float("nan")))
        self.assertEqual(bridge.result({"sol":.499999999})["Sol"],"<50%")

    def test_invalid_inputs(self):
        for item in [None,[],True,{"results":[None],"used_outputs":1},
                     {"used_outputs":1,"results":[{"model":[],"probability":0.1}]}]:
            self.assertEqual(g.family_scores(item),{})
        with patch.object(g,"run_child",return_value=SimpleNamespace(returncode=0,stdout="null\n")):
            self.assertEqual(real_probe(self.job)["reason"],"PROBE_FAILED")
        for r in [{},{"error":"thread is busy"},{"analysis":True},{"analysis_error":"SCORER_ERROR"}]:
            verdict=g.classify({"record":{"thread":self.job},**r},self.job["id"],self.job["model"])
            self.assertEqual(verdict["action"],"UNKNOWN")

    def test_failed_fork_text_excluded(self):
        result={"thread":self.job,"forks":[{"text":"stale output","count":325,"error":"interrupted"}]}
        with patch.multiple(nerf,find_codex_bin=lambda:"offline",_thread_originator=lambda _:"test",
                            NERFED_HOME=str(g.ROOT),PROBES_DIR=str(g.ROOT),ensure_dirs=lambda:None,log_event=lambda *a,**kw:None), \
             patch.object(app,"probe_thread",return_value=result), \
             patch.object(core,"analyze_global_outputs",side_effect=ValueError("NO_SAMPLE")) as scorer:
            r=nerf.run_probe(thread_id=self.job["id"])
            self.assertIsNone(scorer.call_args[0][0][0]["text"])
            self.assertEqual(r["analysis_error"],"NO_SAMPLE")

    def test_cadence(self):
        for seconds,held in [(600,True),(1800,False)]:
            start=time.time()
            state=dict(self.job,generation="new",held=held,started=start)
            g.save(g.statefile(self.job["id"]),state)
            self.assertAlmostEqual(g.deadline(self.job,"new",g.settings()),start+seconds)
            with patch.object(g.time,"time",return_value=start+seconds-1):
                self.assertEqual(g.tick()["due"],0)
        g.save(g.inflight(self.job),dict(self.job,started=time.time(),generation="old"))
        self.assertFalse(g.busy_probe(self.job))

    def test_gates(self):
        stamp=time.time()
        tid=self.job["id"]
        state=dict(self.job,held=True,hold_since=stamp-1,generation="new")
        g.save(g.statefile(tid),state)
        beat=dict(turn=self.job["turn"],time=stamp,generation="old")
        g.save(g.waiting(tid),beat)
        self.assertFalse(g.has_heartbeat(self.job))
        self.assertEqual(panel.execution(self.job,state,"new"),"requested")
        g.save(g.waiting(tid),dict(beat,generation="new"))
        self.assertEqual(panel.execution(self.job,state,"new"),"paused")
        self.assertIn("等待确认",g.notice_text(self.job,dict(state,change="PAUSE",was_waiting=False)))
        self.assertIn("已暂停",g.notice_text(self.job,dict(state,change="WAIT",was_waiting=True)))
        self.assertIn("撤回",g.notice_text(self.job,dict(state,change="RESUME",was_waiting=False)))

    def test_manual_race(self):
        for held in (True,False):
            state=dict(self.job,held=held,manual=held,controlled=22)
            for verdict in ("IN_FAMILY","OUTSIDE","UNKNOWN"):
                result=g.transition(state,self.job,dict(action=verdict),g.settings(),start=20)
                self.assertTrue(result["superseded"])
                self.assertEqual(result["held"],held)

    def test_duplicate_policy(self):
        body=dict(self.job,op="policy",generation="new",version=0,policy="default")
        g.apply_control(body)
        self.assertEqual(g.settings()["version"],0)
        g.apply_control(dict(body,policy="off"))
        g.apply_control(dict(body,policy="off",version=1))
        self.assertEqual(g.settings()["version"],1)
        with self.assertRaises(ValueError):
            g.apply_control(dict(body,version=True))
        with self.assertRaises(ValueError):
            g.apply_control(dict(body,version=1,op="measure",recent="false"))

    def test_listener_restart(self):
        import socket, threading
        first=socket.socket()
        first.bind(("127.0.0.1",0))
        first.listen(1)
        addr=first.getsockname()
        try:
            with self.assertRaises(OSError):
                panel.open_local(addr,timeout=0)
            release=threading.Timer(.09,first.close)
            release.start()
            with panel.open_local(addr,timeout=2,delay=.02) as ready:
                self.assertEqual(ready.server_address,addr)
            release.join()
        finally:
            first.close()
        with patch.object(panel,"LocalServer",side_effect=OSError(22,"invalid")) as create:
            with self.assertRaises(OSError):
                panel.open_local(addr,timeout=2)
            create.assert_called_once()

    def test_log_integrity(self):
        path=g.ROOT/"events.jsonl"
        report=dict(results=[dict(self.job,action="IN_FAMILY",rule=g.FAMILY_RULE,at=time.time(),checked=g.stamp())])
        path.write_text('[]\nnull\n{"results":[null]}\n{"partial"\n'+json.dumps(report)+'\n',encoding="utf-8")
        self.assertTrue(g.recent_state(self.job))
        with patch.object(panel,"lookup_threads",return_value={}):
            self.assertEqual(len(panel.collect_events()),1)
        self.assertEqual(bridge.result(dict(recent=True,verdict="retry"))["检测状态"],"可手动重试")

    def test_copy(self):
        ui=(S/"panel.html").read_text(encoding="utf-8")
        code=(P/"scripts/bridge.py").read_text(encoding="utf-8")
        for phrase in ("跟随已关","暂停复测","待重采样","固定 ·","重新测量"):
            self.assertNotIn(phrase,ui+code)
        for word in ("暂停后复查","页面可见时每秒同步一次","自动滚动","已请求暂停","仅记录","撤回","等待重试"):
            self.assertIn(word,ui)

    def test_checksums(self):
        files=json.loads((ROOT/"checksums.json").read_bytes())["files"]
        paths = {f["path"] for f in files}
        self.assertEqual(len(paths),len(files))
        expected={"plugins/codex-model-guard/"+item.relative_to(P).as_posix()
                  for item in P.rglob("*") if item.is_file() and "__pycache__" not in item.parts}
        self.assertEqual(paths,expected|{".agents/plugins/marketplace.json"})
        for f in files:
            path=(P/f["path"].split("/",2)[2] if f["path"].startswith("plugins/") else ROOT/f["path"])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),f["sha256"],f["path"])
        self.assertFalse(any(f["path"].endswith((".jsonl",".sqlite",".log",".pyc")) for f in files))


if __name__=="__main__":
    unittest.main()
