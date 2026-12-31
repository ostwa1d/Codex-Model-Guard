"""Apple Silicon acceptance test for disposable GitHub runners. No real account or data."""
import json
import os
from pathlib import Path
import platform
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import time

assert sys.platform=="darwin" and platform.machine()=="arm64"
assert os.getenv("GITHUB_ACTIONS")=="true" and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted", \
    "This test registers temporary agents on a disposable hosted runner only"
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
with tempfile.TemporaryDirectory(prefix="guard CI ") as folder:
    user=Path(folder).resolve()
    home=user/"Codex 测试"
    home.mkdir()
    os.environ.update(HOME=str(user),CODEX_HOME=str(home))
    import macos as mac
    assert mac.AGENTS.is_relative_to(user) and mac.HOME==home
    def execute(script,*args,ok=True):
        result=subprocess.run([str(root/(script+".sh")),*args],cwd=user,timeout=140,check=ok)
        if not ok:
            assert result.returncode
    def service(action):
        execute("service",action)
    def wait_for(check):
        stop=time.monotonic()+35
        while not check():
            if time.monotonic()>stop:
                raise RuntimeError("Timeout waiting for agent")
            time.sleep(.25)
    for panel in (True,False):
        assert not mac.loaded(mac.plist(panel).stem)
    assert not mac.panel_status()
    db=sqlite3.connect(home/"state_10.sqlite")
    db.execute("""CREATE TABLE threads(id TEXT,model TEXT,model_provider TEXT,name TEXT,
               rollout_path TEXT,updated_at INTEGER,thread_source TEXT,archived INTEGER)""")
    db.close()
    execute("install")
    execute("install")
    assert not (home/"hooks.json").exists()
    assert not (mac.BASE/"enabled.json").exists()
    service("stage")
    modified=mac.RUNTIME/"codex-model-guard/scripts/panel.html"
    raw=modified.read_bytes()
    modified.write_bytes(b"fixture local changes")
    execute("service","stage",ok=False)
    assert modified.read_bytes()==b"fixture local changes"
    modified.write_bytes(raw)
    print("Local changes preserved")
    try:
        # The test database is empty, so the real scheduler cannot start a probe.
        service("install")
        for panel in (True,False):
            path=mac.plist(panel)
            spec=plistlib.loads(path.read_bytes())
            assert spec["RunAtLoad"] and mac.loaded(path.stem)
            if not panel:
                assert spec["StartInterval"]==60
            subprocess.run(["plutil","-lint",str(path)],check=True)
        hooks=json.loads((home/"hooks.json").read_bytes())["hooks"]
        assert set(hooks)=={"PreModelRequest","PreToolUse"}
        assert not (home/"auth.json").exists()
        wait_for(lambda:(mac.BASE/"heartbeat.json").exists())
        assert json.loads((mac.BASE/"heartbeat.json").read_bytes())["status"]=="OK"
        mcp=json.loads((mac.CATALOG/mac.PREFIX/".mcp.json").read_bytes())["mcpServers"]["model_guard"]
        response=subprocess.check_output([mcp["command"],*mcp["args"],"status"],timeout=20)
        assert json.loads(response)["已启用扫描"]
        previous=json.loads((mac.BASE/"enabled.json").read_bytes())["generation"]
        service("stop")
        assert not (mac.BASE/"enabled.json").exists() and mac.panel_status()["generation"] is None
        service("start")
        stamp=(mac.BASE/"enabled.json").read_bytes()
        assert previous!=json.loads(stamp)["generation"]==mac.panel_status()["generation"]
        def idle():
            status=subprocess.check_output(["launchctl","print",mac.domain()+"/"+mac.plist(False).stem])
            return b"state = running" not in status
        wait_for(idle)
        service("update")
        wait_for(lambda:mac.panel_status().get("panel_version")=="1.3.1")
        assert stamp==(mac.BASE/"enabled.json").read_bytes()
        print("Agents, scheduler, loopback and MCP ready. Settings preserved.")
    finally:
        service("remove")
        execute("uninstall")
    assert not (home/"hooks.json").exists()
    assert not (mac.BASE/"enabled.json").exists()
    assert all(not mac.plist(x).exists() and not mac.loaded(mac.plist(x).stem) for x in (False,True))
    print("macOS smoke test complete")
