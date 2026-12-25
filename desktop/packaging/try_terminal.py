"""Temporary on a real Windows or Mac: the installed `cogito` in a real console with a scripted model.
usage: try_terminal.py COMMAND CORE_PYTHON   (needs pyte; pywinpty on Windows)"""
import sys,os;sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)));os.environ['CORE_PY']=sys.argv[2]
from term import *
import term
if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8',errors='replace')
CMD=(['cmd.exe','/c'] if WIN else [])+[sys.argv[1]];ok=True
if WIN:Term.type=lambda s,t:s.send(t)
def check(n,g,x=''):
    global ok;ok&=bool(g);print('ok ' if g else 'BAD',n,'' if g else str(x)[-1500:],flush=True)
P=('close_plan',{'problem':'suma() resta','constraints':['No cambiar la firma'],'design':'Cambiar el operador.','checks':['cat calc.py']})
def answer(b):
    u=said(b)[-1];n=sum(1 for x in b['messages'][max(i for i,x in enumerate(b['messages']) if x['role']=='user' and not str(x['content']).startswith('[harness]')):] if x['role']=='assistant')
    if 'You are the Verifier. Another' in said(b)[0]:return 'VERDICT: APPROVED\nCOMMIT: x'
    def of(*steps):return steps[n] if n<len(steps) else 'Hecho.'
    if 'arregla' in u:return of(P,('read',{'path':'calc.py'}),('write',{'path':'calc.py','content':'def suma(a, b):\n    return a + b\n'}),'Corregí la suma en español: ñ, ó.')
    if 'borra' in u:return of(P,('shell',{'command':'rm -rf ../fuera'}))
    if 'lento' in u:return of(P,('shell',{'command':'sleep 30'}))
    return 'Respuesta a: '+u[-80:]
def pids():
    if WIN:return subprocess.run(['powershell','-NoProfile','-Command',"Get-CimInstance Win32_Process | Where-Object {$_.CommandLine -like '*cogito.cli*' -and $_.Name -like 'python*'} | ForEach-Object {\"$($_.ProcessId) $([math]::Round($_.WorkingSetSize/1MB)) $($_.CommandLine)\"}"],capture_output=True,text=True).stdout.strip().splitlines()
    return [l for l in subprocess.run(['ps','-axo','pid=,rss=,command='],capture_output=True,text=True).stdout.splitlines() if 'cogito.cli' in l and 'try_terminal' not in l]
m=Model(answer);h=Home(m.port,{'calc.py':'def suma(a, b):\n    return a - b\n'});os.mkdir(h.d+'/fuera');print(h.cfg)
subprocess.run('git init -q && git config user.name A && git config user.email a@x && git add -A && git commit -qm uno',shell=True,cwd=h.proj,env=h.env)
def ready(t):return t.until('/ comandos',60)
def quit(t):
    t.send('\x03');time.sleep(.3);t.send('\x03');time.sleep(.3);t.send('\x03');return t.exit(30)
r=subprocess.run([*CMD,'--version'],env=h.env,capture_output=True,text=True,stdin=subprocess.DEVNULL);check('--version',r.stdout.startswith('cogito, version'),r);print(r.stdout.strip())
t=Term(CMD,h,['arregla la suma'],rows=40);d=t.until('›',60);a=time.time()-t.t0;check('the message field is drawn',d,t.show());check('ready',ready(t) or 'Implementador' in t.all(),t.show());print('   drawn %.2f s, ready %.2f s'%(a,time.time()-t.t0))
check('the three roles work',t.until('✓ Aprobado',60) and t.until('Listo ·',10),t.all());v=t.all();check('accents and the diff','Corregí la suma en español: ñ, ó.' in v and '+1 −1' in v,v);check('the file changed','a + b' in open(h.proj+'/calc.py').read());print(t.show())
print('   memory (MB or kB):',pids())
t.say('borra eso');check('asks',t.until('1. Permitir',30),t.show());time.sleep(1);t.send('2');check('refused',t.until('✕ Rechazado',10) and os.path.isdir(h.d+'/fuera'),t.show());t.until(lambda:t.all().count('Listo ·')==2,15)
t.say('borra eso ya');t.until(lambda:'1. Permitir' in t.show(),30);time.sleep(1);t.send('\r');check('allowed',t.until(lambda:not os.path.isdir(h.d+'/fuera'),15),t.show());t.until(lambda:t.all().count('Listo ·')==3,15)
t.say('algo lento');t.until('Ejecutando sleep 30',20);t.send('\x1b');check('Esc stops',t.until('■ Detenido',20),t.show())
t.say('/model dos');check('/model',t.until('Modelo: Dos 8B',20),t.show());t.say('/mcp');check('/mcp',t.until('Agregar…',10),t.show());t.send('\x1b');time.sleep(.6)
t.say('!echo hola-propio');check('! runs',t.until(lambda:t.all().count('hola-propio')>=2,10),t.show());time.sleep(.5);t.say('/context');check('/context',t.until('Libre',10),t.show())
t.send('\x0f');check('Ctrl+O',t.until('q cerrar',6),t.show());t.send('q');time.sleep(.8)
c=quit(t);check('exit 0',c==0,(c,t.show()));time.sleep(1);check('nothing left running',not pids(),pids())
t=Term(CMD,h,['-c']);check('-c brings it back',t.until('Corregí la suma en español',60),t.all());time.sleep(.5);t.say('/resume');check('/resume',t.until('Supr eliminar',10),t.show());t.send('\x1b');time.sleep(.6);quit(t)
def run(*a,stdin=None):return subprocess.run([*CMD,*a],cwd=h.proj,env=h.env,capture_output=True,timeout=90,**({'input':stdin.encode()} if stdin is not None else {'stdin':subprocess.DEVNULL}))
t0=time.time();r=run('-p','di año');check('-p, in UTF-8',r.returncode==0 and r.stdout.decode('utf-8').strip().endswith('di año'),r);print('   one answer in %.2f s'%(time.time()-t0))
r=run('-p','resume',stdin='tubería ñ\n');check('a pipe joins','tubería ñ' in r.stdout.decode('utf-8','replace'),r);r=run('-p','--output-format','json','hola');check('json',json.loads(r.stdout)['ok'],r);time.sleep(1);check('nothing left running',not pids(),pids())
print('ALL OK' if ok else 'FAILED');sys.exit(not ok)
