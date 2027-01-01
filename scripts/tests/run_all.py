"""Run every test of a checkout in parallel, the two slow files split into shards
to reduce elapsed time. Usage: run_all.py <checkout> [jobs]"""
import subprocess,sys,re,time,concurrent.futures as cf
from pathlib import Path
root=Path(sys.argv[1]); jobs=int(sys.argv[2]) if len(sys.argv)>2 else 3
t=root/'scripts/tests'; units=[]
cls=None; names=[]
for line in (t/'test_oc.py').read_text(encoding='utf-8').splitlines():
    m=re.match(r'class (\w+)',line)
    if m: cls=m[1]
    m=re.match(r'    def (test_\w+)',line)
    if m: names.append(f'test_oc.{cls}.{m[1]}')
n=8
units=[(f'test_oc[{i}]',names[i::n]) for i in range(n)]
vn=[];cls=None
for line in (t/'test_verify_task.py').read_text(encoding='utf-8').splitlines():
    m=re.match(r'class (\w+)',line)
    if m: cls=m[1]
    m=re.match(r'    def (test_\w+)',line)
    if m: vn.append(f'test_verify_task.{cls}.{m[1]}')
units+=[(f'test_verify[{i}]',vn[i::4]) for i in range(4)]
units+=[(p.stem,[p.stem]) for p in sorted(t.glob('test_*.py')) if p.stem not in('test_oc','test_verify_task')]
def run(u):
    s=time.time(); r=subprocess.run([sys.executable,'-m','unittest',*u[1]],cwd=t,capture_output=True,text=True,stdin=subprocess.DEVNULL)
    ran=re.search(r'Ran (\d+)',r.stderr); return u[0],r.returncode,int(ran[1]) if ran else 0,time.time()-s,r.stderr
bad=0;tot=0;s=time.time()
with cf.ThreadPoolExecutor(jobs) as ex:
    for name,rc,ran,el,err in ex.map(run,units):
        tot+=ran; print(f'{name:28} rc={rc} ran={ran} {el:.0f}s', flush=True)
        if rc: bad+=1; print(err)
print('oc tests listed',len(names),'| total ran',tot,'| failed units',bad,f'| {time.time()-s:.0f}s')
sys.exit(bool(bad))
