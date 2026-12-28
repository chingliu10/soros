"""Windows worker. Pull-only authenticated API; no network listener or remote code loading."""
import argparse, hashlib, json, math, os, subprocess, sys, time, uuid
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.parse import urlparse,quote
from .runtime import Lock
from .brokers.monitoring import account_snapshot
from .core.common import stamp
from .strategies.registry import load_strategy, STRATEGIES
from .managed_slots import ManagedSignalSlots,same_demo

def ms():return int(time.time()*1000)
def atomic(path,obj):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    with tmp.open('w',encoding='utf8') as f:
        json.dump(obj,f,indent=2);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)
def read_json(path,default):
    if not Path(path).exists():return default
    return json.loads(Path(path).read_text(encoding='utf8'))
def env_file(path):
    if not Path(path).exists():return
    for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
        line=line.strip()
        if not line or line.startswith('#') or '=' not in line:continue
        k,v=line.split('=',1);v=v.strip()
        if len(v)>1 and v[0]==v[-1] and v[0] in ('"',"'"):v=v[1:-1]
        os.environ.setdefault(k.strip(),v)
def api_call(url,worker_id,token,body):
    req=Request(url.rstrip('/')+'/api/worker/'+quote(worker_id,safe='')+'/heartbeat',
                data=json.dumps(body,allow_nan=False).encode(),method='POST',
                headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
    with urlopen(req,timeout=5) as resp:return json.load(resp)
def is_alive(pid):
    if not pid:return False
    if os.name=='nt':
        import ctypes
        k=ctypes.WinDLL('kernel32',use_last_error=True)
        k.OpenProcess.argtypes=[ctypes.c_uint32,ctypes.c_int,ctypes.c_uint32]
        k.OpenProcess.restype=ctypes.c_void_p
        k.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_uint32]
        k.CloseHandle.argtypes=[ctypes.c_void_p]
        h=k.OpenProcess(0x00100000,0,int(pid))
        if not h:
            # Access denied is ambiguous. Never assume that a protected process is gone.
            return ctypes.get_last_error()==5
        try:return k.WaitForSingleObject(h,0)==258
        finally:k.CloseHandle(h)
    try:os.kill(int(pid),0);return True
    except ProcessLookupError:return False
    except PermissionError:return True
def spool_batch(path,offset,run_id,limit=60):
    """A stable event ID per line; offsets advance only after server acknowledgement."""
    path=Path(path)
    if not path.exists():return [],offset
    out=[];size=0
    with path.open('rb') as f:
        f.seek(offset)
        while len(out)<limit:
            start=f.tell();raw=f.readline()
            if not raw or not raw.endswith(b'\n'):break
            try:p=json.loads(raw.decode('utf8'))
            except (UnicodeError,ValueError):p=dict(utc=stamp(ms()),event='TELEMETRY_PARSE_ERROR',reason='Inspect local telemetry at byte '+str(start))
            if not isinstance(p,dict) or not p.get('event') or not p.get('utc') or len(raw)>95000:
                p=dict(utc=stamp(ms()),event='TELEMETRY_OVERSIZE_OR_INVALID',reason='Inspect original local telemetry at byte '+str(start))
            size+=len(raw)
            if size>700000 and out:break
            eid=hashlib.sha256(run_id.encode()+str(start).encode()+b':'+raw).hexdigest()
            out.append(dict(id=eid,run_id=run_id,payload=p));offset=f.tell()
    return out,offset
def real_arm(account):
    if not account or account.get('mode')!=2:return False
    phrase='LIVE '+account['login']+' '+account['server']
    try:
        limits=[float(os.environ[k]) for k in ('SOROS_REAL_MAX_RISK','SOROS_REAL_MAX_LOTS')]
        return os.getenv('SOROS_REAL_ARM')==phrase and all(math.isfinite(v) and v>0 for v in limits)
    except (KeyError,ValueError):return False
def probe(symbol,terminal):
    import MetaTrader5 as mt5
    if not (mt5.initialize(terminal) if terminal else mt5.initialize()):
        raise RuntimeError('MT5 initialize failed: '+str(mt5.last_error()))
    try:
        a=mt5.account_info();t=mt5.terminal_info()
        if not a or not t or not t.connected:raise RuntimeError('MT5 is not connected')
        if not mt5.symbol_select(symbol,True):raise RuntimeError('Configured symbol not available in MT5')
        account=account_snapshot(mt5,a)
        algo=bool(a.trade_allowed and a.trade_expert and t.trade_allowed and not getattr(t,'tradeapi_disabled',False))
        return account,algo
    finally:mt5.shutdown()
class Agent:
    def __init__(self,url,worker_id,token,symbol,root,terminal=None,managed_expected=None):
        self.url=url;self.id=worker_id;self.token=token;self.symbol=symbol;self.root=Path(root);self.terminal=terminal
        self.root.mkdir(parents=True,exist_ok=True)
        self.lock=Lock(self.root/'agent.lock')
        self.state_path=self.root/'agent-state.json'
        self.state=read_json(self.state_path,dict(run=None,pid=None,offset=0,drained=False,last_engine=None,attempts=0))
        self.proc=None;self.account={};self.algo=False;self.online=False;self.last_probe=0;self.retry_at=0
        self.detail='Waiting for MT5';self.status='idle';self.last_ack=0;self.report_state='starting'
        self.managed_expected=managed_expected
        self.slots=None if managed_expected else ManagedSignalSlots(worker_id,url,token,symbol,terminal,self.root)
        if managed_expected and self.state.get('run') and self.state['run'].get('mode')!='signals':
            self.lock.close();raise RuntimeError('Managed signal slot contains an unexpected execution run; manual review required')
    def save(self):atomic(self.state_path,self.state)
    def paths(self,run):
        rid=str(uuid.UUID(run['id']))
        if rid!=run['id']:raise ValueError('Invalid run identity')
        p=self.root/'runs'/rid;p.mkdir(parents=True,exist_ok=True)
        return p/'control.json',p/'telemetry.jsonl',p/'child-output.log'
    def lease(self,action):
        run=self.state.get('run')
        if run:
            c,_,_=self.paths(run)
            atomic(c,dict(run_id=run['id'],action=action,updated_ms=ms()))
    def running(self):
        if self.proc is not None:
            if self.proc.poll() is None:return True
            self.proc=None
            self.state['pid']=None
            self.save()
            return False
        return is_alive(self.state.get('pid'))
    def account_matches(self,run):
        if self.managed_expected is not None and (run.get('mode')!='signals' or not same_demo(self.account,self.managed_expected,self.symbol)):return False
        return (self.online and self.account.get('login')==run['account_login'] and
                self.account.get('server')==run['account_server'] and self.account.get('currency')==run['account_currency'] and
                (run['mode']=='signals' or (run['mode']=='demo' and self.account.get('mode')==0) or
                 (run['mode']=='real' and real_arm(self.account))))
    def launch(self,run):
        if self.managed_expected is not None and (run.get('mode')!='signals' or not same_demo(self.account,self.managed_expected,self.symbol)):
            raise RuntimeError('Managed worker is restricted to its enrolled demo signals')
        strategy=load_strategy(run['strategy_version_id'])
        if getattr(strategy,'DEMO_ONLY',False) and (run['mode'] not in ('signals','demo') or self.account.get('mode')!=0):
            raise ValueError('Execution Test is restricted to demo accounts')
        if getattr(strategy,'SIGNALS_ONLY',False) and (run['mode']!='signals' or self.account.get('mode')!=0):
            raise ValueError('This strategy supports read-only demo-account signal monitoring only')
        if run['symbol']!=self.symbol or run['mode'] not in ('signals','demo','real'):raise ValueError('Unsupported worker symbol or mode')
        if not self.account_matches(run):raise RuntimeError('Worker account identity or execution mode mismatch')
        c,t,out=self.paths(run);self.lease('PAUSE')
        cmd=[sys.executable,'-m',getattr(strategy,'RUNNER_MODULE','soros_engine.runtime'),'--strategy',run['strategy_version_id'],'--mode',run['mode'],
             '--symbol',run['symbol'],'--account',run['account_login'],'--server',run['account_server'],
             '--run-id',run['id'],'--control-file',str(c),'--telemetry-file',str(t)]
        if self.terminal:cmd+=['--terminal',self.terminal]
        if run['mode']!='signals':
            for key in ('risk_money','max_lots','max_spread','max_slippage'):
                v=float(run[key])
                if not math.isfinite(v) or v<=0:raise ValueError('Invalid execution limit')
                cmd+=['--'+key.replace('_','-'),str(v)]
        if run['mode']=='real':
            if float(run['risk_money'])>float(os.environ['SOROS_REAL_MAX_RISK']) or float(run['max_lots'])>float(os.environ['SOROS_REAL_MAX_LOTS']):raise ValueError('Local real trading ceiling exceeded')
            cmd+=['--confirm-real']
        environ=os.environ.copy()
        environ.pop('SOROS_WORKER_TOKEN',None);environ.pop('SOROS_API_URL',None)
        # Child's Python interpreter and module are locally installed; no remote code or shell command.
        self.state['may_have_started']=True;self.save()
        with out.open('ab') as f:
            self.proc=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=f,stderr=f,env=environ,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0)
        self.state['pid']=self.proc.pid;self.state['last_engine']=None;self.state['drained']=False
        self.state['attempts']=int(self.state.get('attempts',0))+1;self.save()
        self.status='starting';self.report_state='starting';self.detail='Starting local strategy process'
        self.retry_at=ms()+15000
    def adopt_run(self,run):
        self.state.update(run=run,pid=None,offset=0,drained=False,last_engine=None,attempts=0,may_have_started=False)
        self.save();self.lease('PAUSE');self.retry_at=0
    def collect(self):
        run=self.state.get('run')
        if not run:return [],0
        _,log,_=self.paths(run)
        events,offset=spool_batch(log,int(self.state.get('offset',0)),run['id'])
        for e in events:
            p=e['payload'];kind=p['event']
            if kind=='ENGINE_HEARTBEAT':
                self.state['last_engine']=p
                if p.get('halt'):self.detail=p['halt']
            if kind=='DRAINED':self.state['drained']=True
            if kind=='PROBE_COMPLETE':self.detail='Synthetic test completed; drain & stop before starting another test.'
            if kind=='CONTROL_STATE':
                self.report_state={'RUN':'running','PAUSE':'paused','DRAIN':'draining'}.get(p.get('action'),'error')
            if kind=='START':
                self.state['attempts']=0;self.report_state='starting'
            if kind in ('HALT_NEW_ENTRIES','EXISTING_HALT','ENGINE_STOPPED'):self.detail=p.get('reason','Engine halted')
        return events,offset
    def update_health(self,alive):
        if alive:
            h=self.state.get('last_engine')
            if h:
                from datetime import datetime
                try:age=ms()-int(datetime.fromisoformat(h['utc']).timestamp()*1000)
                except (ValueError,KeyError,TypeError):age=10**9
                self.online=bool(h.get('connected') and age<=35000)
                self.account=h.get('account') or self.account;self.algo=bool(h.get('algo_allowed'))
                if h.get('halt'):self.detail=h['halt']
                self.report_state={'RUN':'running','PAUSE':'paused','DRAIN':'draining'}.get(h.get('control'),self.report_state)
                self.status='error' if h.get('halt') else self.report_state
                if age>35000:self.status='offline';self.detail='Engine heartbeat stale; new entries paused'
            else:
                self.online=False;self.status='starting'
        elif ms()-self.last_probe>4000:
            self.last_probe=ms()
            try:self.account,self.algo=probe(self.symbol,self.terminal);self.online=True
            except Exception as e:self.online=False;self.algo=False;self.detail=str(e);self.status='offline'
    def cycle(self):
        alive=self.running()
        events,offset=self.collect()
        self.update_health(alive)
        if self.managed_expected is not None and not same_demo(self.account,self.managed_expected,self.symbol):
            self.online=False;self.algo=False;self.detail='Managed worker waiting for its enrolled demo account'
        local=self.state.get('run')
        report=None
        if local:
            if self.state.get('drained') and not alive:
                self.report_state='stopped';self.status='stopped'
            elif not alive:
                self.report_state='error';self.status='error'
            report=dict(id=local['id'],state=self.report_state,drained=bool(self.state.get('drained') and not alive),detail=self.detail)
        else:
            self.status='idle' if self.online else 'offline'
        body=dict(account=self.account,symbol=self.symbol,online=self.online,algo_allowed=self.algo,
                  real_armed=False if self.managed_expected else real_arm(self.account),status=self.status,detail=self.detail,run=report,events=events,
                  managed_slots_v1=self.slots is not None,supported_strategies=list(STRATEGIES))
        if self.managed_expected is not None:body['algo_allowed']=False
        result=api_call(self.url,self.id,self.token,body)
        if result.get('accepted')!=len(events):raise RuntimeError('Incomplete telemetry acknowledgement')
        self.last_ack=ms();self.state['offset']=offset;self.save()
        if self.slots is not None:
            try:self.slots.sync(result.get('managed_slots',[]),self.account,self.online)
            except Exception as e:print('Managed slots unavailable:',type(e).__name__,flush=True)
        desired=result.get('run')
        if desired and self.managed_expected is not None and desired.get('mode')!='signals':
            self.lease('PAUSE');self.detail='Managed worker rejected an execution command';return
        if not desired:
            if local and self.state.get('drained') and not alive:
                # Last acknowledged batch may have more rows; flush them before dropping run.
                _,log,_=self.paths(local)
                if not log.exists() or self.state['offset']>=log.stat().st_size:
                    self.state.update(run=None,pid=None,offset=0,drained=False,last_engine=None,attempts=0);self.save()
            elif local:self.lease('PAUSE')
            return
        if local and desired['id']!=local['id']:
            if not alive and self.state.get('drained'):self.adopt_run(desired)
            else:
                self.lease('PAUSE');self.detail='Run ownership mismatch; manual reconciliation required';return
        elif not local:self.adopt_run(desired)
        else:self.state['run']=desired;self.save()
        if self.state.get('drained'):return
        # Tracking runs never submit orders. A stopped, exited/never-started
        # tracking process can acknowledge drain without launching obsolete code.
        # Execution may acknowledge without a child only if we have explicit
        # durable evidence that this run never attempted to spawn a process.
        if desired['desired_state']=='stopped' and not alive and (desired['mode']=='signals' or self.state.get('may_have_started') is False):
            self.state['drained']=True;self.save();self.detail='Run stopped without an active strategy process';return
        action={'running':'RUN','paused':'PAUSE','stopped':'DRAIN'}.get(desired['desired_state'],'PAUSE')
        if alive:
            # Maintain management while paused/disconnected. Fresh lease required for entries.
            if self.status=='offline' or not self.account_matches(desired) or (desired['mode']!='signals' and not self.algo):
                if action!='DRAIN':action='PAUSE'
            self.lease(action)
        elif ms()>=self.retry_at:
            if int(self.state.get('attempts',0))>=3:
                self.detail='Repeated startup failures. Inspect child-output.log; restart supervisor after correcting MT5.'
                self.report_state='error';self.status='error';self.lease('PAUSE');return
            try:self.launch(desired)
            except Exception as e:self.detail=str(e);self.retry_at=ms()+10000;self.status='error'
    def run(self):
        print('SOROS worker',self.id,'symbol',self.symbol,'local state',self.root,flush=True)
        try:
            while True:
                try:self.cycle()
                except Exception as e:
                    # A stale/missing lease independently blocks new entries in the child.
                    try:self.lease('PAUSE')
                    except OSError:pass
                    print('Worker waiting:',str(e)[:300],flush=True)
                    # If the dashboard is unreachable, restart a previously assigned
                    # execution worker in PAUSE only, so it can reconcile/manage.
                    local=self.state.get('run')
                    if self.managed_expected is None and local and local['mode']!='signals' and not self.state.get('drained') and not self.running() and ms()>=self.retry_at and int(self.state.get('attempts',0))<3:
                        try:
                            self.account,self.algo=probe(self.symbol,self.terminal);self.online=True
                            self.launch(local)
                        except Exception as recover:
                            self.retry_at=ms()+15000;print('Recovery waiting:',str(recover)[:300],flush=True)

                time.sleep(2)
        except KeyboardInterrupt:
            self.lease('PAUSE')
            print('Supervisor stopped; child remains in entry-paused mode to manage existing positions, if running.',flush=True)
        finally:
            if self.slots is not None:self.slots.close()
            self.lock.close()
def main():
    p=argparse.ArgumentParser();p.add_argument('--env',default='worker.env');p.add_argument('--managed-child',action='store_true');a=p.parse_args()
    env_file(a.env)
    url=os.getenv('SOROS_API_URL','');worker=os.getenv('SOROS_WORKER_ID','');token=os.getenv('SOROS_WORKER_TOKEN','')
    symbol=os.getenv('SOROS_SYMBOL','XAUUSDm')
    u=urlparse(url)
    if not worker or not all(c.isalnum() or c in '-_' for c in worker) or not token or 'REPLACE_' in token or len(token)<32:raise SystemExit('Configure worker ID and token in worker.env')
    if u.scheme!='https' and not (u.scheme=='http' and u.hostname in ('127.0.0.1','localhost','::1')):
        raise SystemExit('Use HTTPS for remote worker communication (HTTP permitted only on loopback)')
    if symbol not in ('XAUUSD','XAUUSDm','XAUUSDc'):raise SystemExit('Only supported XAUUSD symbols are enabled')
    root=os.getenv('SOROS_DATA_DIR') or str(Path.home()/'soros_worker'/worker)
    expected=None
    if a.managed_child:
        expected=dict(login=os.getenv('SOROS_SLOT_EXPECTED_LOGIN'),server=os.getenv('SOROS_SLOT_EXPECTED_SERVER'),currency=os.getenv('SOROS_SLOT_EXPECTED_CURRENCY'),symbol=symbol)
        if not all(expected.values()):raise SystemExit('Missing expected managed demo account')
    Agent(url,worker,token,symbol,root,os.getenv('SOROS_TERMINAL') or None,managed_expected=expected).run()
if __name__=='__main__':main()
