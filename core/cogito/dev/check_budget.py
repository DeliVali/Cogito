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

import contextlib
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
LATE = ("langgraph", "langchain_core", "langsmith", "bashlex", "onnxruntime", "numpy", "PIL",
        "prompt_toolkit")
#: MB of `cogito` in a terminal beside its core (`cogito.terminal`). 30 measured (Linux,
#: 2026-12-25); with the core, a third of what the window takes.
TERMINAL_MB = 42
#: Percent of one core while it waits for the person: it draws nothing then. 0.1 measured.
TERMINAL_IDLE = 1.0


def _memory(pid: int) -> float:
    rollup = Path(f"/proc/{pid}/smaps_rollup")
    if rollup.exists():
        found = re.search(r"^Pss:\s+(\d+)", rollup.read_text(), re.M)
        if found:
            return int(found[1]) / 1024
    asked = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True)
    return int(asked.stdout.strip() or 0) / 1024


def _cpu_seconds(pid: int) -> float:
    asked = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True)
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        fields = stat.read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    seconds = 0.0
    for part in asked.stdout.strip().split(":"):
        seconds = 60 * seconds + float(part or 0)
    return seconds


def _terminal(env: dict[str, str], project: Path) -> tuple[float, float, float]:
    """`cogito` in a pseudo-terminal: seconds to a message field, MB and idle CPU percent once
    its core is ready."""
    import pty
    import signal
    import threading

    began = time.perf_counter()
    pid, screen = pty.fork()
    if pid == 0:
        os.chdir(project)
        os.execve(sys.executable, [sys.executable, "-m", "cogito.cli"], {**env, "TERM": "xterm"})
    seen = bytearray()

    def read() -> None:
        try:
            while data := os.read(screen, 65536):
                seen.extend(data)
        except OSError:
            return

    def wait_for(text: str) -> float:
        for _ in range(1500):
            if text.encode() in seen:
                return time.perf_counter() - began
            time.sleep(0.02)
        raise SystemExit(f"Budget: the terminal never showed {text!r}")

    threading.Thread(target=read, daemon=True).start()
    try:
        drawn = wait_for("›")
        wait_for("/ comandos")
        time.sleep(2)
        used, since = _cpu_seconds(pid), time.perf_counter()
        time.sleep(4)
        idle = 100 * (_cpu_seconds(pid) - used) / (time.perf_counter() - since)
        held = _memory(pid)
        os.write(screen, b"\x04")
        for _ in range(200):
            if os.waitpid(pid, os.WNOHANG)[0]:
                return drawn, held, idle
            time.sleep(0.1)
        raise SystemExit("Budget: the terminal did not close")
    except BaseException:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
        raise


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
        drawn, held, idle = _terminal(env, project)
    if early:
        problems.append(f"loaded before the first message: {', '.join(early)}")
    if rest > REST_MB:
        problems.append(f"{rest:.0f} MB with a session open; the budget is {REST_MB}")
    if held > TERMINAL_MB:
        problems.append(f"{held:.0f} MB for the terminal; the budget is {TERMINAL_MB}")
    if idle > TERMINAL_IDLE:
        problems.append(f"{idle:.1f} % of a core for a terminal at rest; the budget is {TERMINAL_IDLE}")
    if turn > TURN_MB:
        problems.append(f"{turn:.0f} MB with a turn's parts loaded; the budget is {TURN_MB}")
    for problem in problems:
        print(f"Over budget: {problem}", file=sys.stderr)
    if not problems:
        print(f"Budget OK: {rest:.0f} MB open, {turn:.0f} MB for a turn, ready in {seconds:.1f} s.")
        print(f"Terminal OK: {held:.0f} MB, {idle:.1f} % at rest, ready to type in {drawn:.1f} s.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
