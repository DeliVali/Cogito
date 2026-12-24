"""The local search engine, installed and started for real by the app's own code.
usage: PYTHON test_local_search.py CHECKOUT/core WORKDIR   (any system; needs internet)"""
import os, sys, time, json, subprocess, threading, urllib.request
sys.path.insert(0, sys.argv[1])
from pathlib import Path
work = Path(sys.argv[2]); work.mkdir(parents=True, exist_ok=True)
os.environ["COGITO_DATA_DIR"] = str(work / "data")
from cogito import procs
from cogito.setup import searxng
from cogito.setup.catalog import SEARXNG
def alive(p):
    if os.name == "nt": return procs.alive(p)
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(p)], capture_output=True, text=True).stdout.strip()
    return bool(out) and out[0] != "Z"
def tree(p): return procs.tree(p) if os.name == "nt" else [p]
bad = 0
def check(name, ok, extra=""):
    global bad; bad += not ok; print("ok " if ok else "BAD", name, extra, flush=True)
key = {"nt": "win-x64"}.get(os.name, "linux-x64" if sys.platform == "linux" else "mac-arm64")
art = SEARXNG.install.artifacts.get(key)
check("this system has it", art is not None, key)
comps = work / "components"
base = searxng.home(comps)
if not searxng.ready_marker(comps).is_file():
    import hashlib, zipfile
    t = time.time(); z = work / "s.zip"
    if not z.is_file(): urllib.request.urlretrieve(art.url, z)
    check("same file", hashlib.sha256(z.read_bytes()).hexdigest() == art.sha256)
    dest = base / searxng.COMMIT; dest.mkdir(parents=True, exist_ok=True)
    zipfile.ZipFile(z).extractall(dest)
    searxng.finish_install(comps)
    print("installed in", round(time.time() - t, 1), "s", flush=True)
class C:
    def component(self, i): return SEARXNG
    def detect(self, c): return type("D", (), {"found": True})()
    def is_declined(self, *a): return False
    def install(self, i): return {}
    def wait_install(self, *a, **k): return True
    def failure(self, i): return None
    def platform(self): return key
if len(sys.argv) > 3:  # the child that is killed, below
    s = searxng.SearxngService(C(), components_dir=comps, directory=work / "state2", level=lambda: "on")
    s.use(40); print(s._proc.pid if s._proc else 0, s._port, flush=True); time.sleep(600)
s = searxng.SearxngService(C(), components_dir=comps, directory=work / "state", level=lambda: "on")
t = time.time(); url = s.use(45); check("answers", url is not None, f"{time.time()-t:.1f} s {s.status()}")
if url is None: print((work / "state/searxng.log").read_text(errors="replace")[-2500:])
else:
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        r = json.load(op.open(url + "/search?format=json&q=python+asyncio+gather", timeout=20))
        print("results", len(r["results"]), [x[0] for x in r["unresponsive_engines"]][:13], flush=True)
        check("search page speaks JSON", "results" in r)
        if os.environ.get("NET"): check("finds pages", len(r["results"]) > 0)
    except Exception as e: check("search page speaks JSON", False, repr(e))
    port = s._port; pid = s._proc.pid; below = tree(pid); s.stop(); time.sleep(1.5)
    check("stops whole", not any(alive(p) for p in [pid, *below]), str(below))
p = subprocess.Popen([sys.executable, __file__, sys.argv[1], sys.argv[2], "child"], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
line = ""
while line.count(" ") != 1 or not line.split()[0].isdigit():
    line = p.stdout.readline()
    if not line: break
pid = int(line.split()[0]) if line else 0; below = tree(pid) if pid else []
p.kill(); time.sleep(5)
check("gone with the app killed", bool(pid) and not any(alive(q) for q in [pid, *below]), f"{pid} {below}")
print("ALL OK" if not bad else "FAILED"); sys.stdout.flush(); os._exit(bool(bad))
