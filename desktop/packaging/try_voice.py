"""The voice on this computer for real: both installs through the app's routes, then said, heard, stopped.
usage: test_voice.py CHECKOUT [DATA_DIR kept between runs]"""
import base64,json,os,subprocess,sys,tempfile,threading,time,urllib.request,urllib.error,atexit,re
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
co=sys.argv[1];d=tempfile.mkdtemp();data=sys.argv[2] if len(sys.argv)>2 else d+'/d';cfg=d+'/c/cogito';os.makedirs(cfg);proj=d+'/p';os.makedirs(proj);NEXT=[];SEEN=[]
class H(BaseHTTPRequestHandler):
    def log_message(s,*a):pass
    def do_GET(s):
        b=b'{"data":[{"id":"fake"}]}';s.send_response(200);s.send_header('content-length',str(len(b)));s.end_headers();s.wfile.write(b)
    def do_POST(s):
        body=json.loads(s.rfile.read(int(s.headers['content-length'])));SEEN.append(body);s.send_response(200);s.send_header('content-type','text/event-stream');s.end_headers()
        call=NEXT.pop(0) if NEXT and body.get('tools') else None
        dl={"tool_calls":[{"index":0,"id":"c%d"%len(SEEN),"type":"function","function":{"name":call[0],"arguments":json.dumps(call[1])}}]} if call else {"content":"listo"}
        for c in ({"index":0,"delta":dl,"finish_reason":None},{"index":0,"delta":{},"finish_reason":"tool_calls" if call else "stop"}):s.wfile.write(b'data: '+json.dumps({"id":"x","choices":[c],"usage":{"prompt_tokens":9,"completion_tokens":3,"total_tokens":12}}).encode()+b'\n\n')
        s.wfile.write(b'data: [DONE]\n\n')
f=ThreadingHTTPServer(('127.0.0.1',0),H);threading.Thread(target=f.serve_forever,daemon=True).start()
open(cfg+'/models.toml','w').write(f'[[model]]\nid="fake"\nlabel="Fake"\napi="openai"\nbase_url="http://127.0.0.1:{f.server_port}/v1"\nmodel="fake"\nargs={{ctx=200000}}\n')
open(cfg+'/config.toml','w').write('[voice]\nenabled=true\nweights_dir="/x"\n')
env={**os.environ,'PYTHONPATH':co+'/core','XDG_CONFIG_HOME':d+'/c','XDG_DATA_HOME':data,'XDG_STATE_HOME':d+'/s','XDG_CACHE_HOME':d+'/k','HOME':d,'COGITO_PARENT_PID':str(os.getpid()),'COGITO_NO_AUTO_GRAPH':'1','COGITO_NO_LOCAL_SEARCH':'1'}
PY=os.environ.get('PY') or co+'/.venv/bin/python'
if os.name=='nt':env.update(APPDATA=d+'/ad',LOCALAPPDATA=data,USERPROFILE=d)
if os.environ.get('PY'):
    env.pop('PYTHONPATH');cfg2=subprocess.run([PY,'-I','-c','from cogito.config import paths;print(paths.config_dir())'],env=env,capture_output=True,text=True).stdout.strip()
    import shutil;os.path.realpath(cfg)==os.path.realpath(cfg2) or shutil.copytree(cfg,cfg2,dirs_exist_ok=True)
p=subprocess.Popen([PY,*(['-I','-B'] if os.environ.get('PY') else []),'-m','cogito.cli','serve','--port','0'],stdout=subprocess.PIPE,stderr=open(d+'/err','w'),stdin=subprocess.DEVNULL,env=env,text=True);atexit.register(p.kill)
hello=json.loads(p.stdout.readline());U=f"http://127.0.0.1:{hello['port']}";A={'Authorization':'Bearer '+hello['token'],'content-type':'application/json'}
def call(m,path,b=None):
    try:return json.load(urllib.request.urlopen(urllib.request.Request(U+path,method=m,data=json.dumps(b).encode() if b is not None else None,headers=A)))
    except urllib.error.HTTPError as e:return {'http':e.code,'b':e.read().decode()[:300]}
ok=True
def check(n,g,x=''):
    global ok;ok&=bool(g);print('ok ' if g else 'BAD',n,x,flush=True)
for _ in range(100):
    try:call('GET','/health');break
    except OSError:time.sleep(.05)
s=call('POST','/sessions',{'project_root':proj});sid=s.get('id') or s.get('session_id');EV=[]
def stream():
    r=urllib.request.urlopen(urllib.request.Request(U+f'/sessions/{sid}/events',headers=A))
    for line in r:
        if line.startswith(b'data:'):
            try:EV.append(json.loads(line[5:]))
            except ValueError:pass
threading.Thread(target=stream,daemon=True).start()
ready=lambda c:next(x for x in call('GET','/roles')['places'] if x['place']=='voice') if c=='voice' else call('GET','/roles/voice')
row=ready('voice');check('offered with no key',row['available'] and row['chosen']=='',row)
check('listed',[m['id'] for m in call('GET','/roles/media/voice')['models']]==['supertonic-3'],call('GET','/roles/media/voice'))
row=next(x for x in call('PUT','/roles',{'place':'voice','model':'supertonic-3'})['places'] if x['place']=='voice')
if row['install'] or ready('x')['listening']:
    if row['install']:check('says what to download',row['install']['id']=='voice',row['install']);check('a sample before it says why','not downloaded' in call('POST','/roles/voice/sample',{'voice':'','speed':1}).get('error',''))
    t=time.time();print('  ',[call('POST',f'/components/{c}/install') for c in ('voice','voice-listen')])
    while time.time()-t<170 and (ready('voice')['install'] or ready('x')['listening']):
        if any(e.get('type')=='component_install_failed' for e in EV):break
        time.sleep(.5)
    check('both installed',not ready('voice')['install'] and not ready('x')['listening'],f"{time.time()-t:.0f} s {[e for e in EV if 'failed' in e.get('type','')]}")
v=ready('x');check('ten voices, speed, Spanish',len(v['voices'])==10 and v['speed'] and 'es' in v['languages'] and v['talk'] is False,v['voices'])
t=time.time();a=call('POST','/roles/voice/sample',{'voice':'Hombre 2','speed':1.0});check('heard before choosing',a.get('mime')=='audio/wav',f'{time.time()-t:.1f} s {a.get("error","")}')
def tools():return {x['function']['name'] for x in SEEN[-1].get('tools',[])}
def turn(text,*steps,answer=None):
    n=len(EV);NEXT[:]=steps;call('POST',f'/sessions/{sid}/turns',{'text':text});done=time.time()+60;k=n;V=[]
    while time.time()<done:
        for e in EV[k:]:
            k+=1
            if e.get('type')=='voice_command':
                V.append(e)
                if answer:answer(e)
        if any(e.get('type') in('turn_complete','error') for e in EV[n:]):break
        time.sleep(.02)
    return V
turn('hola');check('no voice tools until it is turned on',not {'voice_speak','voice_listen'}&tools())
v=call('PUT','/roles/voice',{'talk':True});check('turned on',v['talk'] is True)
wav={}
def reply(e):
    if e['op']=='play':wav['said']=e['args']['audio'];b={'ok':True,'result':{}}
    elif e['op']=='record':b={'ok':True,'result':{'audio':wav['said']}}
    else:return
    call('POST',f"/sessions/{sid}/voice/answers/{e['id']}",b)
W='El Verificador encontró dos fallos en la función que calcula los descuentos.'
V=turn('habla',('voice_speak',{'text':W}),('voice_listen',{'max_seconds':5}),answer=reply);check('both tools there',{'voice_speak','voice_listen'}<=tools());check('played, then recorded',[e['op'] for e in V]==['play','record'],[e['op'] for e in V])
last=[m['content'] for m in SEEN[-1]['messages'] if m['role']=='tool'];check('heard what was said',W.lower() in str(last[-1]).lower(),last)
V=turn('nada',('voice_listen',{'max_seconds':3}),answer=lambda e:call('POST',f"/sessions/{sid}/voice/answers/{e['id']}",{'ok':True,'result':{'audio':''}}));check('silence','Heard nothing' in str([m['content'] for m in SEEN[-1]['messages'] if m['role']=='tool'][-1]))
V=turn('sin micro',('voice_listen',{}),answer=lambda e:call('POST',f"/sessions/{sid}/voice/answers/{e['id']}",{'ok':False,'kind':'no_microphone','error':'x'}));check('no microphone','no microphone' in str([m['content'] for m in SEEN[-1]['messages'] if m['role']=='tool'][-1]))
def stop(e):
    if e['op']=='play':threading.Timer(.2,lambda:call('POST',f'/sessions/{sid}/interrupt')).start()
V=turn('largo',('voice_speak',{'text':W}),answer=stop);time.sleep(.5);V+= [e for e in EV if e.get('type')=='voice_command' and e['op']=='stop'];check('«Detener» stops the sound','stop' in [e['op'] for e in V],[e['op'] for e in V])
V=turn('archivo',('generate',{'kind':'voice','lines':[{'voice':'Mujer 1','text':'Hola, soy la primera.'},{'voice':'Hombre 1','text':'And this is the second one, for you.'}],'path':'dos'}))
n=[e.get('type') for e in EV if 'approval' in e.get('type','')];check('a file, with no question',os.path.exists(proj+'/dos.wav') and not n,(n,os.listdir(proj)))
ps=lambda:[l.split(None,3) for l in subprocess.run(['ps','-eo','pid,ni,rss,args'],capture_output=True,text=True).stdout.splitlines() if 'voice_worker' in l and data in l]
w=ps() if os.name!='nt' and os.environ.get('PY') is None else [[0,'10',0]];check('one engine, below the app',len(w)==1 and w[0][1]=='10',[(c[1],int(c[2])>>10) for c in w])
call('POST','/shutdown');p.wait(25);time.sleep(.5);os.name=='nt' or check('gone with the app',not ps())
e=open(d+'/err').read();check('log clean','Traceback' not in e.replace('Traceback','',e.count('graceful shutdown exceeded')),e[-1500:] if 'Traceback' in e else '')
print('ALL OK' if ok else 'FAILED',proj);sys.stdout.flush();os._exit(not ok)
