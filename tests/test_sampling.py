"""Network inheritance, late replies and diagnostics. All RPC traffic is simulated."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import uuid

P = Path(__file__).resolve().parents[1]/"plugins/codex-model-guard"
S = P/"runtime/codex-model-guard/scripts"
N = P/"runtime/codex-nerfed-win"
sys.path[:0] = [str(S),str(N),str(P/"scripts")]
import guard as g
import dashboard_server as panel
import codex_appserver as app
import nerfed_win as nerf
import bridge


class SlowTransport:
    """Replay the observed handshake delay, then finish a staggered set of responses."""
    def __init__(self):
        self.now=1000.
        self.notifications=[]
        self.started=[]
        self.interrupts=[]
        self.closed=False

    def request(self,method,params,timeout):
        if method=="turn/start":
            self.started.append(params["threadId"])
            return {"turn":{"id":"t"}}
        assert method=="turn/interrupt"
        self.interrupts.append(params["threadId"])

    def wait_for_notifications(self,seen,timeout):
        self.now+=timeout
        for index,delay in enumerate((154,167,196)):
            if self.now==1000+delay:
                thread=self.started[index]
                self.notifications.extend([
                    dict(method="item/completed",params=dict(threadId=thread,item=dict(
                         type="agentMessage",phase="final_answer",text="fixture"))),
                    dict(method="turn/completed",params=dict(threadId=thread,
                         turn=dict(status="completed",id="t")))])


class Sampling(unittest.TestCase):
    def setUp(self):
        self.job=dict(id=str(uuid.uuid4()),turn=str(uuid.uuid4()),model="gpt-6.3-astra",
                      provider="openai",name="fixture")
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        m=patch.multiple(g,HOME=self.root,ROOT=self.root,PREFS=self.root/"settings.json",
                         NOTICES=self.root/"notices",discover=lambda *_:{self.job["id"]:self.job})
        m.start()
        self.addCleanup(m.stop)
        g.save(self.root/"enabled.json",{"generation":"test"})

    def test_replacing_heartbeat_does_not_clear_hold(self):
        path=Mock()
        path.read_text.side_effect=[PermissionError(),PermissionError(),'{"held":true}']
        with patch.object(g.time,"sleep") as sleep:
            self.assertTrue(g.read(path,{})["held"])
            self.assertEqual(sleep.call_count,2)
            path.read_text.side_effect=PermissionError()
            with self.assertRaises(PermissionError):
                g.read(path,{})
            self.assertEqual(sleep.call_count,7)
            path.read_text.side_effect=FileNotFoundError()
            self.assertEqual(g.read(path,{}),{})

    def test_slow_streams_finish_without_resubmission(self):
        for limit,expected in ((140,0),(g.SAMPLE_TIMEOUT,3)):
            rpc=SlowTransport()
            forks=[dict(id=str(n),prompt="fixture") for n in range(3)]
            with patch.object(app.time,"time",side_effect=lambda:rpc.now):
                app.run_turns(rpc,forks,rpc.now+limit)
            self.assertEqual(len([f for f in forks if f["text"]=="fixture"]),expected)
            self.assertEqual(len(rpc.interrupts),3-expected)
            self.assertEqual(rpc.started,["0","1","2"])

    def test_probe_budgets_and_history(self):
        with patch.object(nerf,"run_probe",return_value={"error":"codex thread/turns/list timed out"}) as probe:
            self.assertEqual(g.sample(self.job)["reason"],"HISTORY_TIMEOUT")
            self.assertEqual(probe.call_args.kwargs["timeout"],300)
            self.assertEqual(probe.call_args.kwargs["queries"],3)
            self.assertEqual(probe.call_args.kwargs["thread_id"],self.job["id"])
        rpc=Mock()
        rpc.request.return_value={"data":[]}
        app.list_turns(rpc,self.job["id"])
        self.assertEqual(rpc.request.call_args.args[-1],60)
        self.assertGreater(g.PROBE_TIMEOUT,g.SAMPLE_TIMEOUT+120)
        self.assertGreater(g.INFLIGHT_LIMIT,g.PROBE_TIMEOUT+g.PREFLIGHT_TIMEOUT)

    def test_process_only_proxy(self):
        proxy="http://127.0.0.1:3128"
        with patch.object(g,"windows_loopback_proxy",return_value=proxy):
            original={"APP":"fixture","NO_PROXY":"example.org"}
            out,source=g.sample_environment("openai",original)
            self.assertEqual(source,"system")
            self.assertEqual(out["HTTPS_PROXY"],proxy)
            self.assertIn("localhost",out["NO_PROXY"])
            self.assertIn("example.org",out["NO_PROXY"])
            self.assertNotIn("HTTPS_PROXY",original)
            for provider,env in (("other",{}),("openai",{"no_proxy":"*"}),
                                 ("openai",{"NO_PROXY":"chatgpt.com"}),
                                 ("openai",{"HTTP_PROXY":""}),("openai",{"https_proxy":"existing"}),
                                 ("openai",{"ALL_PROXY":"existing"})):
                self.assertEqual(g.sample_environment(provider,env)[0],env)
        with patch.object(g,"windows_loopback_proxy",return_value=None):
            self.assertEqual(g.sample_environment("openai",{}),({},"default"))

    def test_only_configured_windows_loopback_is_eligible(self):
        if sys.platform!="win32":
            self.assertIsNone(g.windows_loopback_proxy())
            return
        import urllib.request
        import winreg
        proxy="http://127.0.0.1:3128"
        with (patch.object(winreg,"QueryValueEx",side_effect=FileNotFoundError) as pac,
              patch.object(urllib.request,"getproxies_registry") as discover,
              patch.object(urllib.request,"proxy_bypass_registry",return_value=False) as bypass):
            for bad in ({},{"https":"http://example.invalid:1234"},{"https":"http://user@localhost:3128"},
                        {"https":"http://localhost:0"},{"https":"http://127.0.0.1:99999"},
                        {"https":proxy,"http":"http://localhost:3129"}):
                discover.return_value=bad
                self.assertIsNone(g.windows_loopback_proxy())
            discover.return_value={"https":proxy,"http":proxy}
            self.assertEqual(g.windows_loopback_proxy(),proxy)
            bypass.return_value=True
            self.assertIsNone(g.windows_loopback_proxy())
            bypass.return_value=False
            pac.side_effect=None
            pac.return_value=("https://example.invalid/config.pac",1)
            self.assertIsNone(g.windows_loopback_proxy())

    def test_pass_proxy_to_private_client(self):
        env={"HTTPS_PROXY":"http://127.0.0.1:3128"}
        with patch.object(app,"AppServer") as constructor:
            rpc=constructor.return_value
            rpc.initialize.side_effect=app.AppServerError("simulated failure")
            with self.assertRaises(app.AppServerError):
                app.probe_thread("fixture","id",env=env)
            self.assertEqual(constructor.call_args.kwargs["env"],env)
            rpc.close.assert_called_once()

    def fixture(self,errors):
        sample=dict(id="1234567890",record=dict(thread=self.job,elapsed_s=141.5,
                    forks=[dict(error=x) for x in errors]))
        return sample

    def test_legacy_replay_has_no_side_effects(self):
        probe=self.fixture(["fork timed out: no answer within 139 s"]*3)
        f=self.root/(probe["id"]+".json")
        g.save(f,probe)
        old=f.read_bytes()
        row=dict(self.job,rule=g.FAMILY_RULE,action="UNKNOWN",reason="NO_SAMPLE",probe=probe["id"])
        with patch.object(nerf,"PROBES_DIR",str(self.root)):
            data=panel.project(row)
        self.assertEqual(data["reason"],"SAMPLE_TIMEOUT")
        self.assertEqual(data["issues"],{"SAMPLE_TIMEOUT":3})
        self.assertEqual(data["elapsed_s"],141.5)
        self.assertEqual(data["verdict"],"retry")
        self.assertEqual(f.read_bytes(),old)
        self.assertEqual(row["reason"],"NO_SAMPLE")
        self.assertFalse(g.statefile(self.job["id"]).exists())

    def test_category_mapping_does_not_log_provider_messages(self):
        for message,code in (("Invalid prompt: usage policy","REJECTED"),("429 too many requests","RATE_LIMIT"),
                             ("Connection reset","CONNECTION"),("authentication failed","AUTH_REQUIRED"),
                             ("codex thread/read timed out","HISTORY_TIMEOUT"),("no finished turn","NO_HISTORY")):
            sample=self.fixture([message+" PRIVATE"]*3)
            decision=g.classify(sample,self.job["id"],self.job["model"])
            self.assertEqual(decision["action"],"UNKNOWN")
            self.assertEqual(decision["reason"],code)
            self.assertNotIn("PRIVATE",json.dumps(decision))
            held=g.transition(dict(self.job,held=True),self.job,decision)
            self.assertEqual(held["change"],"WAIT")
            self.assertTrue(held["held"])
            self.assertTrue(held["retry_minutes"])

    def test_partial_score_survives_refusal(self):
        probe=self.fixture([None,None,"Invalid prompt: usage policy PRIVATE"])
        probe["analysis"]=dict(used_outputs=2,unknown_probability=.09,results=[
            dict(model="gpt-6.3-astra",probability=.9),dict(model="gpt-6.2-sol",probability=.01)])
        decision=g.classify(probe,self.job["id"],self.job["model"])
        self.assertEqual(decision["action"],"IN_FAMILY")
        self.assertEqual(decision["issues"],{"REJECTED":1})
        out=bridge.result(panel.project(dict(decision,**self.job)))
        self.assertEqual((out["有效样本数"],out["采样分支数"]),(2,3))
        self.assertEqual(out["分支问题"],{"服务端拒绝请求":1})
        self.assertNotIn("PRIVATE",json.dumps(out))

    def test_late_result_is_not_applied_to_another_turn(self):
        def simulate(job):
            g.discover.return_value={job["id"]:dict(job,turn=str(uuid.uuid4()))}
            return dict(action="OUTSIDE",top="unrelated",samples=1,attempts=3,issues={"SAMPLE_TIMEOUT":2})
        with patch.object(g,"discover",return_value={self.job["id"]:self.job}),patch.object(g,"probe",simulate):
            result=g.check(self.job,"test")
        self.assertEqual(result["action"],"STALE")
        self.assertNotIn("top",result)
        self.assertEqual(result["issues"],{"SAMPLE_TIMEOUT":2})
        self.assertFalse(g.statefile(self.job["id"]).exists())


if __name__=="__main__":
    unittest.main()
