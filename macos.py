"""Apple Silicon installer. Registration, local runtime and scheduled agents are separate."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import time
import uuid

SOURCE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser().resolve()
BASE = HOME/"model-guard"
MARKET = "model-guard-local"
PLUGIN = "codex-model-guard"
PLUGIN_ID = PLUGIN+"@"+MARKET
PREFIX = "plugins/"+PLUGIN+"/"
CATALOG = BASE/"plugin-source"
RUNTIME = BASE/"runtime"
GUARD = RUNTIME/PLUGIN/"scripts/guard.py"
PANEL = GUARD.with_name("dashboard_server.py")
AGENTS = Path.home()/"Library/LaunchAgents"
LABEL = "io.github.ostwa1d.model-guard"
PYTHON = Path(sys.executable).absolute()
FLAGS = [str(PYTHON), "-I", "-B", "-X", "utf8"]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def replace(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("."+path.name+"."+uuid.uuid4().hex)
    try:
        with tmp.open("xb") as f:
            f.write(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def safe(root, rel):
    path = root/rel
    require(rel and not Path(rel).is_absolute() and ".." not in Path(rel).parts
            and path.resolve() == path.absolute() and path.resolve().is_relative_to(root),
            f"Unsafe package path: {rel}")
    return path


def deploy(runtime=False):
    """Check all sources and local ownership before replacing any installed file."""
    manifest = json.loads((SOURCE/"checksums.json").read_bytes())["files"]
    target = RUNTIME if runtime else CATALOG
    receipt = BASE/("mac-runtime.json" if runtime else "mac-catalog.json")
    old = json.loads(receipt.read_bytes()) if receipt.exists() else {}
    new = {}
    todo = []
    for row in manifest:
        name = row["path"]
        require(name.startswith(PREFIX) or name == ".agents/plugins/marketplace.json", name)
        data = safe(SOURCE, name).read_bytes()
        require(digest(data) == row["sha256"], "Package check failed: "+name)
        if runtime:
            if not name.startswith(PREFIX+"runtime/"):
                continue
            name = name.removeprefix(PREFIX+"runtime/")
        elif name == PREFIX+".mcp.json":
            # Finder and launchd need not inherit shell aliases or Homebrew PATH.
            config = json.loads(data)
            server = config["mcpServers"]["model_guard"]
            server["command"] = str(PYTHON)
            server["args"] = [*FLAGS[1:], str(CATALOG/PREFIX/"scripts/bridge.py")]
            data = (json.dumps(config, indent=2)+"\n").encode()
        dst = safe(target, name)
        require(name not in new, "Duplicate file: "+name)
        new[name] = digest(data)
        current = digest(dst.read_bytes()) if dst.exists() else None
        if current == new[name]:
            continue
        require(current is None or old.get(name) == current, f"Preserving modified file: {dst}")
        todo.append((name, dst, current, data))
    required = (["codex-model-guard/scripts/guard.py","codex-nerfed-win/modeltrace_core.py",
                 "codex-nerfed-win/bank/LICENSE-ModelTrace.txt","codex-nerfed-win/LICENSE-is-gpt-nerfed.txt",
                 "codex-nerfed-win/LICENSE","codex-nerfed-win/THIRD_PARTY_NOTICES.md"]
                if runtime else [".agents/plugins/marketplace.json",PREFIX+".mcp.json",PREFIX+"scripts/bridge.py"])
    require(set(required) <= new.keys(), "Incomplete release manifest")
    if runtime:
        run(*FLAGS,SOURCE/PREFIX/"runtime/codex-nerfed-win/modeltrace_core.py","--check")
    backup = BASE/"backups"/("mac-"+uuid.uuid4().hex)
    applied = []
    try:
        for name,dst,current,data in todo:
            require((digest(dst.read_bytes()) if dst.exists() else None)==current, f"Changed: {dst}")
            if current:
                replace(backup/name,dst.read_bytes())
            replace(dst,data)
            applied.append((name,dst,current))
            require(digest(dst.read_bytes())==new[name],"Copy failed: "+name)
        replace(receipt,json.dumps(new,indent=2).encode())
    except Exception:
        for name,dst,current in reversed(applied):
            if current:
                replace(dst,(backup/name).read_bytes())
            else:
                dst.unlink(missing_ok=True)
        raise


def run(*args, capture=False, check=True):
    return subprocess.run([str(x) for x in args],check=check,timeout=100,
                          text=True,capture_output=capture)


def executable(name):
    exe=shutil.which(name)
    require(exe and Path(exe).is_absolute(), f"Missing executable: {name}")
    return exe


def plugin(remove=False):
    cli=executable("codex")
    def call(*args):
        return json.loads(run(cli,"plugin",*args,"--json",capture=True).stdout)
    catalogs=call("marketplace","list")["marketplaces"]
    found=next((m for m in catalogs if m["name"]==MARKET),None)
    if found:
        require(Path(found["root"]).resolve()==CATALOG, "Marketplace name already in use")
    if remove:
        if found:
            installed=call("list","--marketplace",MARKET)["installed"]
            if any(row["pluginId"]==PLUGIN_ID for row in installed):
                run(cli,"plugin","remove",PLUGIN_ID)
            run(cli,"plugin","marketplace","remove",MARKET)
        print("Plugin removed. Scheduled agents, settings and logs are separate.")
        return
    deploy()
    require(call("marketplace","add",CATALOG)["marketplaceName"]==MARKET,"Unexpected marketplace")
    call("add",PLUGIN_ID)
    installed=call("list","--marketplace",MARKET)["installed"]
    require(any(x["pluginId"]==PLUGIN_ID and x["installed"] and x["enabled"] for x in installed),
            "Plugin is not enabled. Inspect the Codex plugin settings.")
    print("Installed Codex Model Guard. No new sampling or hook approvals.")
    print("Optional monitoring: ./service.sh install. Existing service: ./service.sh update.")


def node():
    bundled=Path.home()/".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node"
    for path in (str(bundled), shutil.which("node")):
        if not path or not Path(path).is_file() or not Path(path).is_absolute():
            continue
        try:
            info=run(path,"-p","process.arch+' '+process.versions.node",capture=True).stdout.split()
            if len(info)==2 and info[0]=="arm64" and int(info[1].split(".")[0])>=20:
                return path
        except (OSError,ValueError,subprocess.SubprocessError):
            continue
    raise RuntimeError("Use an arm64 Node.js 20+ installation")


def agent(panel, cli, node_path):
    path = os.pathsep.join(dict.fromkeys([str(Path(x).parent) for x in [cli,node_path,PYTHON]]
                                          +["/opt/homebrew/bin","/usr/local/bin","/usr/bin","/bin","/usr/sbin","/sbin"]))
    spec = dict(Label=LABEL+(".panel" if panel else ""),
                ProgramArguments=[*FLAGS,str(PANEL if panel else GUARD),"serve" if panel else "tick"],
                EnvironmentVariables={"CODEX_HOME":str(HOME),"PATH":path,"NERFED_WIN_CODEX_BIN":cli,
                                      "MODEL_GUARD_NODE":node_path},
                WorkingDirectory=str(BASE),RunAtLoad=True,Umask=0o077,ProcessType="Background")
    if panel:
        spec.update(KeepAlive=True,ThrottleInterval=10)
    else:
        spec["StartInterval"]=60
    return spec


def domain():
    return "gui/"+str(os.getuid())


def plist(panel):
    return AGENTS/(LABEL+(".panel" if panel else "")+".plist")


def loaded(label):
    return run("/bin/launchctl","print",domain()+"/"+label,capture=True,check=False).returncode==0


def verify_owner(panel):
    file=plist(panel)
    require(not file.is_symlink(),"Refusing to follow an agent symlink")
    if file.exists():
        spec=plistlib.loads(file.read_bytes())
        require(spec.get("Label")==file.stem and spec.get("ProgramArguments",[])[-2:] ==
                [str(PANEL if panel else GUARD),"serve" if panel else "tick"],
                f"Different installation owns {file}")
    else:
        require(not loaded(file.stem), "Another agent owns "+file.stem)


def unload(panel):
    file=plist(panel)
    verify_owner(panel)
    if file.exists() and loaded(file.stem):
        run("/bin/launchctl","bootout",domain()+"/"+file.stem)
        for _ in range(60):
            if not loaded(file.stem):
                break
            time.sleep(.1)
        require(not loaded(file.stem),"Agent is still running")


def load(panel, spec):
    file=plist(panel)
    verify_owner(panel)
    raw=plistlib.dumps(spec)
    if file.exists() and raw==file.read_bytes() and loaded(file.stem):
        return
    unload(panel)
    replace(file,raw)
    run("/bin/launchctl","bootstrap",domain(),file)


def panel_status():
    conn=http.client.HTTPConnection("127.0.0.1",18427,timeout=3)
    try:
        conn.request("GET","/api/status")
        response=conn.getresponse()
        return json.loads(response.read(4*1024*1024)) if response.status==200 else {}
    except (OSError,ValueError,http.client.HTTPException):
        return {}
    finally:
        conn.close()


def guard(action):
    return run(*FLAGS,GUARD,action)


def wait_panel():
    until=time.monotonic()+70
    while time.monotonic()<until:
        if panel_status().get("panel_version")=="1.3.1":
            return
        time.sleep(.25)
    raise RuntimeError("Dashboard unavailable. Check port 18427 and the Codex state database.")


def service(action):
    if action=="stage":
        os.environ["MODEL_GUARD_NODE"]=node()
        deploy(runtime=True)
        return
    if action=="status":
        print("Scanner enabled:",(BASE/"enabled.json").exists(), "Dashboard:",bool(panel_status()))
        for panel in (True,False):
            print(plist(panel).stem,"loaded:",loaded(plist(panel).stem))
        if GUARD.is_file() and list(HOME.glob("state_*.sqlite")):
            guard("status")
        return
    for panel in (True,False):
        verify_owner(panel)
    if action in ("stop","remove"):
        if GUARD.exists():
            guard("remove" if action=="remove" else "disable")
        unload(False)
        if action=="remove":
            unload(True)
            for panel in (True,False):
                plist(panel).unlink(missing_ok=True)
        print("Monitoring stopped. Local records preserved.")
        return
    cli=executable("codex")
    node_path=node()
    os.environ["MODEL_GUARD_NODE"]=node_path
    specs=[agent(panel,cli,node_path) for panel in (False,True)]
    if action=="update":
        require(GUARD.is_file(),"No service to update")
        running=[loaded(plist(x).stem) for x in (False,True)]
        state=panel_status() if running[1] else {}
        require(not running[1] or "settings" in state, "Panel unavailable. Retry later.")
        require(not any(j["scanning"] for j in state.get("active",[])+state.get("recent",[])),
                "Measurement is active. Retry after completion.")
        # Pause scheduling during the update without changing generation or releasing a hold.
        if running[0]:
            report=run("/bin/launchctl","print",domain()+"/"+plist(False).stem,capture=True).stdout
            require("state = running" not in report,"Scanner is busy. Retry later.")
        for panel in (False,True):
            if running[panel]:
                unload(panel)
        try:
            deploy(runtime=True)
        finally:
            for panel in (True,False):
                if running[panel]:
                    load(panel,specs[panel])
        if running[1]:
            wait_panel()
        return
    if action=="install":
        if any(plist(x).exists() for x in (False,True)):
            raise RuntimeError("Service already installed. Use update or start.")
        require(not panel_status(), "A dashboard is already listening on port 18427")
        deploy(runtime=True)
        guard("prepare")
    else:
        require(GUARD.is_file() and plist(True).is_file() and plist(False).is_file(),
                "Run ./service.sh install first")
    try:
        load(True,specs[1])
        wait_panel()
        if action!="panel":
            was_enabled=(BASE/"enabled.json").exists()
            guard("enable")
            try:
                load(False,specs[0])
            except Exception:
                if not was_enabled:
                    guard("disable")
                raise
    except Exception:
        if action=="install":
            for panel in (False,True):
                unload(panel)
                plist(panel).unlink(missing_ok=True)
            guard("remove")
        raise
    print("Dashboard: http://127.0.0.1:18427/")
    if action=="install":
        print("Review PreModelRequest and PreToolUse in Codex. No trust permissions were granted.")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("plugin","uninstall","stage","status","install","update",
                                          "start","stop","remove","panel"))
    args=parser.parse_args()
    require(sys.platform=="darwin" and platform.machine()=="arm64","Requires native arm64 Python on macOS")
    require(sys.version_info>=(3,10),"Python 3.10+ required")
    require(os.getuid()!=0,"Run as the signed-in user, without sudo")
    os.umask(0o077)
    os.environ["CODEX_HOME"]=str(HOME)
    HOME.mkdir(exist_ok=True,parents=True)
    require(not BASE.is_symlink(),"Refusing a symlinked runtime root")
    BASE.mkdir(exist_ok=True)
    import fcntl
    with (BASE/"mac-install.lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if args.action in ("plugin","uninstall"):
            plugin(args.action=="uninstall")
        else:
            service(args.action)


if __name__=="__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Model Guard: {exc}",file=sys.stderr)
        if isinstance(exc,subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr[-500:],file=sys.stderr)
        raise SystemExit(1)
