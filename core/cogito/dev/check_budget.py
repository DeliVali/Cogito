"""What the core may take from the machine the model runs on (the person, 2026-12-24: "una app
rápida y veloz sin que consuma tanto recurso del sistema para el modelo local").

Starts the real core on a throwaway home, opens a session, and fails when a change goes past
the budget: memory with a session open, memory once what a turn uses is loaded, and any
module that must not be loaded before the first message. Memory is PSS on Linux and RSS
elsewhere. Seconds are printed and not judged: they depend on the machine.
Run with ``python -m cogito.dev.check_budget``. The whole app's budget is
``desktop/packaging/check-budget.mjs``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

CORE = Path(__file__).resolve().parents[2]

#: MB with a session open and nothing asked. 98 measured (Linux, 2026-12-24).
REST_MB = 120
#: MB with what a turn uses loaded: LangGraph, LangChain and the shell reader. 134 measured.
TURN_MB = 165
#: Packages that only a turn, a voice or a page uses.
LATE = ("langgraph", "langchain_core", "langsmith", "bashlex", "onnxruntime", "numpy", "PIL")


def _memory(pid: int) -> float:
    rollup = Path(f"/proc/{pid}/smaps_rollup")
    if rollup.exists():
        found = re.search(r"^Pss:\s+(\d+)", rollup.read_text(), re.M)
        if found:
            return int(found[1]) / 1024
    asked = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True)
    return int(asked.stdout.strip() or 0) / 1024


def main() -> int:
    if os.name == "nt":
        print("Budget: not measured on Windows.")
        return 0
    problems = []
    with tempfile.TemporaryDirectory() as home:
        folder, project = Path(home) / "config" / "cogito", Path(home) / "project"
        folder.mkdir(parents=True)
        project.mkdir()
        (folder / "models.toml").write_text(
            '[[model]]\nid = "none"\nlabel = "None"\napi = "openai"\n'
            'base_url = "http://127.0.0.1:9/v1"\nmodel = "none"\nargs = { ctx = 32768 }\n'
        )
        (folder / "config.toml").write_text('[estella]\ncommand = "/bin/false"\n')
        env = {
            **os.environ, "PYTHONPATH": str(CORE), "HOME": home, "XDG_CONFIG_HOME": f"{home}/config",
            "XDG_DATA_HOME": f"{home}/data", "XDG_CACHE_HOME": f"{home}/cache",
            "COGITO_PARENT_PID": str(os.getpid()), "COGITO_NO_AUTO_GRAPH": "1",
        }
        began = time.perf_counter()
        with open(f"{home}/imports", "w") as imports:
            core = subprocess.Popen(
                [sys.executable, "-X", "importtime", "-m", "cogito.cli", "serve", "--port", "0"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=imports, env=env, text=True,
            )
        try:
            hello = json.loads(core.stdout.readline())
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def ask(path: str, body: dict) -> dict:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{hello['port']}{path}", json.dumps(body).encode(),
                    {"Authorization": f"Bearer {hello['token']}", "Content-Type": "application/json"},
                )
                return json.load(opener.open(request, timeout=30))

            opened = ask("/sessions", {"project_root": str(project)})
            seconds = time.perf_counter() - began
            time.sleep(3)
            rest = _memory(core.pid)
            loaded = Path(f"{home}/imports").read_text(errors="replace")
            # A package held back on purpose (`graph._neo4j_light`) still prints a line, of
            # a few microseconds.
            early = [
                n for n in LATE
                if any(int(us) > 100 for us in re.findall(rf"\|\s+(\d+) \|\s+{n}$", loaded, re.M))
            ]
            ask(f"/sessions/{opened.get('session_id') or opened.get('id')}/warm", {})
            for _ in range(100):
                time.sleep(0.1)
                if re.search(r"\|\s+bashlex$", Path(f"{home}/imports").read_text(errors="replace"), re.M):
                    break
            time.sleep(1)
            turn = _memory(core.pid)
        finally:
            core.terminate()
            core.wait(20)
    if early:
        problems.append(f"loaded before the first message: {', '.join(early)}")
    if rest > REST_MB:
        problems.append(f"{rest:.0f} MB with a session open; the budget is {REST_MB}")
    if turn > TURN_MB:
        problems.append(f"{turn:.0f} MB with a turn's parts loaded; the budget is {TURN_MB}")
    for problem in problems:
        print(f"Over budget: {problem}", file=sys.stderr)
    if not problems:
        print(f"Budget OK: {rest:.0f} MB open, {turn:.0f} MB for a turn, ready in {seconds:.1f} s.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
