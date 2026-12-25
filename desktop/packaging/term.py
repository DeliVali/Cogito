"""Drives `cogito` in a real pseudo-terminal, with a scripted model. Used by test_terminal.py.
Needs pyte: /home/claude/labvenv."""
import re,json,os,subprocess,sys,tempfile,threading,time,struct,signal
WIN=os.name=='nt'
if WIN:import winpty
else:import pty,fcntl,termios
CORE_PY=os.environ.get('CORE_PY')  # the packaged interpreter, asked where its configuration goes (Windows, macOS)
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import pyte
class Model:
    """answer(body) -> str | (name, args) | [chunks]; delay between chunks."""
    def __init__(s,answer):
        s.seen=[];s.answer=answer;m=s
        class H(BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_GET(self):
                b=b'{"data":[{"id":"fake"},{"id":"fake2"}]}';self.send_response(200);self.send_header('content-length',str(len(b)));self.end_headers();self.wfile.write(b)
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['content-length'])));m.seen.append(body)
                try:out=m.answer(body)
                except Exception as e:out='ERR %r'%e
                if isinstance(out,int):
                    b=b'{"error":{"message":"clave mala"}}';self.send_response(out);self.send_header('content-length',str(len(b)));self.end_headers();self.wfile.write(b);return
                self.send_response(200);self.send_header('content-type','text/event-stream');self.end_headers()
                def c(d,f=None):self.wfile.write(b'data: '+json.dumps({"id":"x","choices":[{"index":0,"delta":d,"finish_reason":f}],**({"usage":{"prompt_tokens":3000,"completion_tokens":40,"total_tokens":3040}} if f else {})}).encode()+b'\n\n');self.wfile.flush()
                try:
                    if isinstance(out,tuple):c({"tool_calls":[{"index":0,"id":"c%d"%len(m.seen),"type":"function","function":{"name":out[0],"arguments":json.dumps(out[1])}}]});c({},'tool_calls')
                    else:
                        for part in ([out] if isinstance(out,str) else out):
                            if isinstance(part,(int,float)):time.sleep(part)
                            else:c({"content":part})
                        c({},'stop')
                    self.wfile.write(b'data: [DONE]\n\n')
                except OSError:pass
        s.srv=ThreadingHTTPServer(('127.0.0.1',0),H);s.port=s.srv.server_port;threading.Thread(target=s.srv.serve_forever,daemon=True).start()
def said(body):return [str(x['content']) for x in body['messages'] if x['role']=='user' and not str(x['content']).startswith('[harness] You are the Architect')]
class Home:
    def __init__(s,port,files=None,models=True,config=''):
        s.d=tempfile.mkdtemp();s.proj=s.d+'/proyecto';cfg=s.d+'/c/cogito';os.makedirs(s.proj)
        s.env={k:v for k,v in os.environ.items() if k not in('NO_COLOR','EDITOR','VISUAL','PYTHONPATH','CI')}|{'XDG_CONFIG_HOME':s.d+'/c','XDG_DATA_HOME':s.d+'/d','XDG_STATE_HOME':s.d+'/s','XDG_CACHE_HOME':s.d+'/k','HOME':s.d,'COGITO_NO_AUTO_GRAPH':'1','COGITO_NO_LOCAL_SEARCH':'1','TERM':'xterm-256color','LANG':'C.UTF-8'}
        if WIN:
            for k,v in(('USERPROFILE',s.d),('LOCALAPPDATA',s.d+'\\Local'),('APPDATA',s.d+'\\Roaming')):s.env[k]=v;os.makedirs(v,exist_ok=True)
        if CORE_PY:cfg=subprocess.run([CORE_PY,'-I','-B','-c','from cogito.config import paths;print(paths.config_dir())'],env=s.env,capture_output=True,text=True,check=True).stdout.strip()
        os.makedirs(cfg,exist_ok=True);s.cfg=cfg
        M=lambda i,l,m:f'[[model]]\nid="{i}"\nlabel="{l}"\napi="openai"\nbase_url="http://127.0.0.1:{port}/v1"\nmodel="{m}"\nargs={{ctx=200000, native_tool_calls=true}}\n'
        open(cfg+'/models.toml','w').write(M('uno','Uno 30B','fake')+M('dos','Dos 8B','fake2') if models else '')
        open(cfg+'/config.toml','w').write(config);open(cfg+'/welcome.toml','w').write('name = "Jeff"\ndone = true\n')
        for n,t in (files or {}).items():
            os.makedirs(os.path.dirname(s.proj+'/'+n) or '.',exist_ok=True);open(s.proj+'/'+n,'w',encoding='utf-8',newline='').write(t)
class Term:
    def __init__(s,cmd,home,args=(),rows=30,cols=100,env=None):
        s.screen=pyte.HistoryScreen(cols,rows,history=5000,ratio=.5);s.stream=pyte.ByteStream(s.screen);s.raw=b'';s.t0=time.time()
        s.dead=None;s.lock=threading.Lock()
        if WIN:
            s.win=winpty.PtyProcess.spawn([*cmd,*args],cwd=home.proj,env={**home.env,**(env or {})},dimensions=(rows,cols));s.pid=s.win.pid;threading.Thread(target=s._read,daemon=True).start();return
        pid,fd=pty.fork()
        if pid==0:
            os.chdir(home.proj);os.execvpe(cmd[0],[*cmd,*args],{**home.env,**(env or {})})
        s.pid,s.fd=pid,fd;fcntl.ioctl(fd,termios.TIOCSWINSZ,struct.pack('HHHH',rows,cols,0,0));threading.Thread(target=s._read,daemon=True).start()
    def _read(s):
        while True:
            try:b=s.win.read(65536).encode() if WIN else os.read(s.fd,65536)
            except (OSError,EOFError):b=b''
            if not b:break
            with s.lock:
                s.raw+=b
                for part in re.split(rb'(\x1b\[\?1049[hl])',b):
                    if part==b'\x1b[?1049h':s.main=s.screen;s.screen=pyte.HistoryScreen(s.main.columns,s.main.lines);s.stream=pyte.ByteStream(s.screen)
                    elif part==b'\x1b[?1049l':s.screen=s.main;s.stream=pyte.ByteStream(s.screen)
                    elif part:s.stream.feed(part)
    def rows(s):
        with s.lock:return [r.rstrip() for r in s.screen.display]
    def all(s):
        with s.lock:
            top=[''.join(l[x].data for x in range(s.screen.columns)).rstrip() for l in s.screen.history.top]
            return '\n'.join(top+[r.rstrip() for r in s.screen.display])
    def show(s):return '\n'.join('| '+r for r in s.rows() if 1)
    def send(s,t):s.win.write(t if isinstance(t,str) else t.decode()) if WIN else os.write(s.fd,t.encode() if isinstance(t,str) else t)
    def type(s,t):s.send('\x1b[200~'+t+'\x1b[201~')
    def say(s,t):
        for ch in t:s.send(ch);time.sleep(.004)
        time.sleep(.12);s.send('\r')
    def until(s,f,secs=10):
        end=time.time()+secs
        while time.time()<end:
            if (f in s.all()) if isinstance(f,str) else f():return True
            time.sleep(.03)
        return False
    def exit(s,secs=20):
        end=time.time()+secs
        while WIN and time.time()<end:
            if not s.win.isalive():return s.win.exitstatus
            time.sleep(.1)
        if WIN:s.win.terminate(True);return 'hung'
        while time.time()<end:
            p,st=os.waitpid(s.pid,os.WNOHANG)
            if p:return os.waitstatus_to_exitcode(st)
            time.sleep(.05)
        os.kill(s.pid,signal.SIGKILL);return 'hung'
