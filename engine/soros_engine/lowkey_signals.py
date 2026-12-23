"""Managed, demo-account-only Lowkey signal runner. It never submits orders."""
import argparse
import json
import sys
import time
from pathlib import Path

from .brokers.monitoring import account_snapshot
from .core.common import SafetyStop
from .runtime import Store, nowms

def control_action(path, run_id):
    try:
        d=json.loads(Path(path).read_text(encoding='utf8'))
        age=nowms()-int(d['updated_ms'])
        if d['run_id']==run_id and -5000<=age<=15000 and d['action'] in ('RUN','PAUSE','DRAIN'):
            return d['action']
    except (OSError,ValueError,TypeError,KeyError):
        pass
    return 'PAUSE'

def verify_demo(mt5,a):
    ac=mt5.account_info()
    term=mt5.terminal_info()
    if not ac or not term or not term.connected:
        return None,None
    if int(ac.login)!=a.account or str(ac.server)!=a.server or ac.trade_mode!=mt5.ACCOUNT_TRADE_MODE_DEMO:
        raise SafetyStop('Lowkey signals require the assigned demo account identity')
    return ac,term

def monitor_module():
    root=Path(__file__).resolve().parents[2]/'research'/'lowkey'
    if not (root/'mt5_lowkey_monitor.py').is_file():
        raise SafetyStop('Install the reviewed Lowkey research modules from the repository')
    sys.path.insert(0,str(root))
    import mt5_lowkey_monitor
    return mt5_lowkey_monitor

def run(mt5,a,store,monitor):
    last_heartbeat=0
    last_control=None
    last_wait=None
    last_wait_at=0
    while True:
        action=control_action(a.control_file,a.run_id)
        if action!=last_control:
            store.log('CONTROL_STATE',action=action)
            last_control=action
        if action=='DRAIN':
            store.log('DRAINED',reason='Read-only signal run has no orders to drain')
            return
        account,terminal=verify_demo(mt5,a)
        now=nowms()
        if now-last_heartbeat>=15000:
            store.log('ENGINE_HEARTBEAT',connected=bool(account),
                      account=account_snapshot(mt5,account) if account else None,
                      algo_allowed=bool(account and account.trade_allowed and account.trade_expert and terminal.trade_allowed and not getattr(terminal,'tradeapi_disabled',False)),
                      control=action,active=None,pending=None,halt='')
            last_heartbeat=now
        if account and action=='RUN':
            try:
                decision=monitor.snapshot(mt5,a.symbol,a.server,30,int(store.data.get('last_bar',0)))
                if decision is not None:
                    # Never attribute a result to another account after a terminal switch.
                    if not verify_demo(mt5,a)[0]:
                        raise monitor.NotReady('Account disconnected during evaluation')
                    if control_action(a.control_file,a.run_id)!='RUN':
                        continue
                    event=dict(decision)
                    event.pop('event',None)
                    signals=event.pop('signal',[])
                    event.pop('strategy',None)
                    store.log('BAR_DECISION',strategy='lowkey_v1',bar_close_utc=event.pop('bar_close'),
                              stage='C2_FRESH',signals=signals,**event)
                    for signal in signals:
                        store.log('SIGNAL',strategy='lowkey_v1',signal_set='C2_FRESH',symbol=a.symbol,
                                  **signal)
                    store.data['last_bar']=decision['bar_close_epoch']
                    store.save()
                    last_wait=None
            except monitor.NotReady as e:
                msg=str(e)
                if msg!=last_wait or now-last_wait_at>=60000:
                    store.log('DATA_WAIT',reason=msg,strategy='lowkey_v1')
                    last_wait,last_wait_at=msg,now
        time.sleep(2)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--strategy',choices=['lowkey_v1'],default='lowkey_v1')
    p.add_argument('--mode',choices=['signals'],default='signals')
    p.add_argument('--symbol',choices=['XAUUSD','XAUUSDm','XAUUSDc'],required=True)
    p.add_argument('--account',type=int,required=True)
    p.add_argument('--server',required=True)
    p.add_argument('--run-id',required=True)
    p.add_argument('--control-file',required=True)
    p.add_argument('--telemetry-file',required=True)
    p.add_argument('--terminal')
    a=p.parse_args()
    import MetaTrader5 as mt5
    if not (mt5.initialize(a.terminal) if a.terminal else mt5.initialize()):
        raise SystemExit('MT5 initialize failed: '+str(mt5.last_error()))
    st=None
    try:
        ac,term=verify_demo(mt5,a)
        if ac is None:
            raise SafetyStop('Demo MT5 connection required')
        monitor=monitor_module()
        safe_server=''.join(c if c.isalnum() or c in '-_' else '_' for c in a.server)
        root=Path.home()/'soros_lowkey_signals'/f'{a.account}_{safe_server}_{a.symbol}'
        st=Store(root,a.telemetry_file)
        st.log('START',mode='signals',strategy='lowkey_v1',model='C2_FRESH',run_id=a.run_id,symbol=a.symbol)
        run(mt5,a,st,monitor)
    except SafetyStop as ex:
        if st:st.log('ENGINE_STOPPED',reason=str(ex))
        print('STOPPED:',ex,flush=True)
        raise SystemExit(1)
    except KeyboardInterrupt:
        print('Lowkey signal monitor stopped. No orders were sent.',flush=True)
    finally:
        if st:st.lock.close()
        mt5.shutdown()

if __name__=='__main__':main()
