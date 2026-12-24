"""A scripted OpenAI-compatible server: tool calls, then a long Markdown answer at a set speed.
Logs when each request arrived and when each reply ended, so the harness's own time per step
is (next request arrival - reply end). usage: fake_model.py PORT LOG [tok_s] [tool_steps]"""
import json, os, sys, time, itertools
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
PORT, LOG = int(sys.argv[1]), open(sys.argv[2], "a", buffering=1)
RATE = float(sys.argv[3]) if len(sys.argv) > 3 else 100.0
STEPS = int(sys.argv[4]) if len(sys.argv) > 4 else 0
BATCH = int(sys.argv[5]) if len(sys.argv) > 5 else 1
WORDS = int(sys.argv[6]) if len(sys.argv) > 6 else 3000
SCRIPT = [("read", {"path": "core/cogito/loop/state.py"}), ("grep", {"pattern": "def _append"}),
          ("glob", {"pattern": "**/*.md"}), ("shell", {"command": "true"}),
          ("read", {"path": "core/cogito/loop/hooks.py"}), ("grep", {"pattern": "class Engine"})]
if os.environ.get("SCRIPT"): SCRIPT = [tuple(x) for x in json.loads(os.environ["SCRIPT"])]
READS = [s for s in SCRIPT if s[0] != "shell"] or SCRIPT
# TESTS: what the model does by what it was last told; one [name, arguments] per step.
BAD, GOOD = "def add(a, b):\n    return a - b\n", "def add(a, b):\n    return a + b\n"
TESTS = {"rompe": [("write", {"path": "calc.py", "content": BAD})], "rompe y deja": [("write", {"path": "calc.py", "content": BAD + "# again\n"})],
         "toca otro": [("write", {"path": "other.py", "content": "x = 1\n"})], "arregla": [("write", {"path": "calc.py", "content": GOOD + "# ok\n"})],
         "arregla y prueba": [("write", {"path": "calc.py", "content": GOOD + "# ok 2\n"}), ("shell", {"command": "python3 -m pytest -q"})],
         "arregla mal": [("shell", {"command": "python3 -m pytest -q test_calc.py"}), ("write", {"path": "calc.py", "content": BAD + "# third\n"})],
         "por comando": [("shell", {"command": "sed -i 's/a + b/a - b/' calc.py"})],
         "lento": [("write", {"path": "test_slow.py", "content": "import time\ndef test_slow():\n    time.sleep(40)\n"})]}
for _k, _v in TESTS.items():
    if any(a.get("path") == "calc.py" for _, a in _v): _v.insert(0, ("read", {"path": "calc.py"}))
def tests_steps(msgs):
    users = [str(m["content"]) for m in msgs if m["role"] == "user" and "Harness status" not in str(m["content"])]
    if "ran the project's tests" in users[-1]: return [] if any("y deja" in u for u in users[-2:-1]) else [("read", {"path": "calc.py"}), ("write", {"path": "calc.py", "content": GOOD})]
    return next((v for k, v in sorted(TESTS.items(), key=lambda kv: -len(kv[0])) if k in users[-1]), [])
STEP = 0
def answer():
    para = ("The **engine** reads `state.py` and keeps the *budget* in one place, so the loop stops "
            "for one reason only and says which.\n\n")
    code = "```python\ndef check(state, budget):\n    if state.step >= budget.max_steps:\n        return 'max_steps'\n    return None\n```\n\n"
    lst = "- first item with `code`\n- second item with **bold**\n- third item\n\n"
    tab = "| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n\n"
    out = []
    for i in itertools.count():
        out.append(f"## Section {i}\n\n" + para * 2 + code + lst + (tab if i % 3 == 0 else ""))
        if sum(len(o.split()) for o in out) > WORDS: return "".join(out)
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def _json(self, o, code=200):
        b = json.dumps(o).encode(); self.send_response(code); self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if "models" in self.path: return self._json({"object": "list", "data": [{"id": "fake", "object": "model"}]})
        if "health" in self.path: return self._json({"status": "ok"})
        self._json({"error": "no"}, 404)
    def do_POST(self):
        t = time.time(); n = int(self.headers.get("content-length", 0)); body = json.loads(self.rfile.read(n) or b"{}")
        if "chat/completions" not in self.path: return self._json({"error": "no"}, 404)
        msgs = body["messages"]
        last_user = max(i for i, m in enumerate(msgs) if m["role"] == "user" and "Harness status" not in str(m["content"]))
        done = sum(1 for m in msgs[last_user:] if m["role"] == "assistant")
        LOG.write(json.dumps({"ev": "req", "t": t, "bytes": n, "msgs": len(msgs), "done": done, "rows_in_order": (lambda r: r == sorted(r) and len(r))([int(str(m["content"]).split()[1]) for m in msgs if m["role"] == "tool" and str(m["content"]).startswith("row ")])}) + "\n")
        self.send_response(200); self.send_header("content-type", "text/event-stream"); self.send_header("connection", "close"); self.end_headers()
        def send(delta, fin=None, usage=None):
            o = {"id": "x", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}
            if usage: o["usage"] = usage
            self.wfile.write(b"data: " + json.dumps(o).encode() + b"\n\n"); self.wfile.flush()
        us = {"prompt_tokens": n // 4, "completion_tokens": 50, "total_tokens": n // 4 + 50}
        try:
            if os.environ.get("TESTS"):
                steps = tests_steps(msgs)
                if done < len(steps):
                    name, args = steps[done]
                    send({"tool_calls": [{"index": 0, "id": f"c{t}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}); send({}, "tool_calls", us)
                else: send({"content": "Listo, está hecho."}); send({}, "stop", us)
            elif os.environ.get("ROLES"):
                global STEP
                if "You are the Verifier. Another" in str([m["content"] for m in msgs if m["role"] == "user"]): send({"content": "VERDICT: APPROVED\nCOMMIT: Agrega hola"}); send({}, "stop", us)
                elif body.get("tools") and STEP < len(SCRIPT):
                    name, args = SCRIPT[STEP]; STEP += 1
                    send({"tool_calls": [{"index": 0, "id": f"c{STEP}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}); send({}, "tool_calls", us)
                else: send({"content": "Listo."}); send({}, "stop", us)
            elif done < STEPS:
                for j in range(BATCH):
                    name, args = (READS if BATCH > 1 else SCRIPT)[(done * BATCH + j) % len(READS if BATCH > 1 else SCRIPT)]
                    args = dict(args)
                    if name == "grep": args["pattern"] += f"|zz{done}_{j}"
                    if name == "read": args["offset"] = 1 + done * BATCH + j
                    if name == "shell": args["command"] = f"true {done}"
                    if name.startswith("mcp") or "n" in args: args["n"] = done * BATCH + j
                    if name == "glob": args["pattern"] = f"**/*{done}_{j}*"
                    send({"tool_calls": [{"index": j, "id": f"c{done}_{j}_{t}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]})
                send({}, "tool_calls", us)
            else:
                text = answer(); step = 4; start = time.time()
                for i in range(0, len(text), step):
                    send({"content": text[i:i+step]})
                    d = start + (i // step + 1) / RATE - time.time()
                    if d > 0: time.sleep(d)
                send({}, "stop", us)
            LOG.write(json.dumps({"ev": "end", "t": time.time(), "done": done}) + "\n")
            self.wfile.write(b"data: [DONE]\n\n"); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError): pass
        self.close_connection = True
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
