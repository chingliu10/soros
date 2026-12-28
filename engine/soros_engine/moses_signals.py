"""Managed signals-only MT5 runner for Moses V1. No order_send or position mutation."""
import argparse,time
from pathlib import Path
from .brokers.monitoring import account_snapshot
from .core.common import SafetyStop,NotReady,stamp
from .runtime import Store,nowms,get_rates,fresh_tick
from .lowkey_signals import control_action
from .strategies.moses import v1

def verify(mt5,a):
    ac=mt5.account_info();term=mt5.terminal_info()
    if not ac or not term or not term.connected:return None,None
    if int(ac.login)!=a.account or str(ac.server)!=a.server or int(ac.trade_mode)!=mt5.ACCOUNT_TRADE_MODE_DEMO:raise SafetyStop('Assigned demo MT5 account identity required')
    return ac,term

def snapshot(mt5,a,last_bar):
    tick=fresh_tick(mt5,a.symbol,max_age=15000)
    through=int(tick.time_msc//60000*60)
    if through<=last_bar:return None
    data={}
    for tf in ('M1','M5','M15'):
        period=v1.PERIODS[tf]
        rows=get_rates(mt5,a.symbol,getattr(mt5,'TIMEFRAME_'+tf),period,through,v1.WARMUP_DAYS)
        if len(rows)<60:raise NotReady('Insufficient warm-up for '+tf)
        if int(rows[-1]['time'])+period!=(through//period)*period:raise NotReady('Closed '+tf+' history not synchronized')
        data[tf]=rows
    # Only current minute; a resumed run never presents an old entry as live.
    if through-int(time.time())//60*60!=0:raise NotReady('Minute changed during history retrieval')
    events=v1.scan(data,through,through)
    return through,events

def run(mt5,a,store):
    last_hb=0;last_action=None;last_wait=None;last_wait_at=0
    while True:
        action=control_action(a.control_file,a.run_id)
        if action!=last_action:store.log('CONTROL_STATE',action=action);last_action=action
        if action=='DRAIN':store.log('DRAINED',reason='Read-only run: no orders to drain');return
        account,terminal=verify(mt5,a);now=nowms()
        if now-last_hb>=15000:
            store.log('ENGINE_HEARTBEAT',connected=bool(account),account=account_snapshot(mt5,account) if account else None,
                      algo_allowed=bool(account and account.trade_allowed and account.trade_expert and terminal.trade_allowed and not getattr(terminal,'tradeapi_disabled',False)),control=action,active=None,pending=None,halt='')
            last_hb=now
        if account and action=='RUN':
            try:
                frame=snapshot(mt5,a,int(store.data.get('last_bar',0)))
                if frame is not None:
                    through,events=frame
                    if not verify(mt5,a)[0] or control_action(a.control_file,a.run_id)!='RUN':continue
                    if int(time.time())//60*60!=through:raise NotReady('Evaluation crossed minute boundary; skip stale decision')
                    for event in events:
                        row=dict(event);row['side']=row.pop('direction');row['decision_utc']=stamp(row['ts']*1000)
                        store.log('MOSES_OPPORTUNITY',strategy=v1.STRATEGY_ID,symbol=a.symbol,**row)
                        if row['stage']=='CONFIRMED':
                            store.log('SIGNAL',strategy=v1.STRATEGY_ID,symbol=a.symbol,**row)
                    store.log('BAR_DECISION',strategy=v1.STRATEGY_ID,bar_close_utc=stamp(through*1000),
                              stage='CONFIRMED' if any(e['stage']=='CONFIRMED' for e in events) else 'WATCH' if events else 'NO_SIGNAL',
                              outcome='SIGNAL' if any(e['stage']=='CONFIRMED' for e in events) else 'NO_SIGNAL',
                              opportunities=len(events),signals=sum(e['stage']=='CONFIRMED' for e in events))
                    store.data['last_bar']=through;store.save();last_wait=None
            except (NotReady,ValueError) as e:
                msg=str(e)
                if msg!=last_wait or now-last_wait_at>=60000:
                    store.log('DATA_WAIT',strategy=v1.STRATEGY_ID,reason=msg);last_wait=msg;last_wait_at=now
        time.sleep(2)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--strategy',choices=[v1.STRATEGY_ID],default=v1.STRATEGY_ID)
    p.add_argument('--mode',choices=['signals'],default='signals')
    p.add_argument('--symbol',choices=['XAUUSD','XAUUSDm','XAUUSDc'],required=True)
    p.add_argument('--account',type=int,required=True);p.add_argument('--server',required=True)
    p.add_argument('--run-id',required=True);p.add_argument('--control-file',required=True);p.add_argument('--telemetry-file',required=True);p.add_argument('--terminal')
    a=p.parse_args()
    import MetaTrader5 as mt5
    if not (mt5.initialize(a.terminal) if a.terminal else mt5.initialize()):raise SystemExit('MT5 initialize failed: '+str(mt5.last_error()))
    st=None
    try:
        if not verify(mt5,a)[0]:raise SafetyStop('Assigned MT5 connection required')
        if not mt5.symbol_select(a.symbol,True):raise SafetyStop('Symbol unavailable')
        server=''.join(c if c.isalnum() or c in '-_' else '_' for c in a.server)
        st=Store(Path.home()/'soros_moses_2024_signals'/f'{a.account}_{server}_{a.symbol}',a.telemetry_file)
        st.log('START',mode='signals',strategy=v1.STRATEGY_ID,model=v1.MODEL,run_id=a.run_id,symbol=a.symbol)
        run(mt5,a,st)
    except SafetyStop as ex:
        if st:st.log('ENGINE_STOPPED',reason=str(ex))
        raise SystemExit(str(ex))
    finally:
        if st:st.lock.close()
        mt5.shutdown()

if __name__=='__main__':main()
