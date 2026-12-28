"""Nested FVG Gold MT5 execution assistant (Python 3.8+).
Default mode is read-only signals. Demo/live execution must be explicitly enabled.
No real/live test was performed during development. Server-side SL and one 2R TP.
Frozen signal engine copied from mt5_nested_gold_retest.py, AUDITED_60.
Execution safety constraints are additional, and actual fills can differ.
Diagnostic logging records strategy stages, without changing the frozen rules.
"""
import argparse, json, math, os, sys, time
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from pathlib import Path
from types import SimpleNamespace
import numpy as np
UTC=timezone.utc
from .core.common import stamp, SafetyStop, NotReady
from .strategies.registry import load_strategy
from .core.risk import (valid,dec,rounded,same_price,protect_prices,valid_protection,
                        entry_kind,calc_risk,size_volume)
from .brokers.monitoring import account_snapshot
from .brokers.mt5 import filling_options,check_request,deal_request,positions,pending_orders,side_of
from .strategies.sniper.v1 import (nested_signals,full_containment,event_row,bias_timeline,context_at,
    policy_deadline,passes_bias,LATENCY_MS,MODEL)
MAGIC=26012191
MODEL='FULL_NESTED_ASYMMETRIC_V1'
SIGNAL_GAP_MS=60000
ENTRY_GAP_MS=10000
COST_BUFFER=.20
POLL=.25


def nowms():return int(time.time()*1000)
def dt(ms):return datetime.fromtimestamp(ms/1000,UTC)
def fresh_tick(mt5,symbol,max_age=ENTRY_GAP_MS):
    tick=mt5.symbol_info_tick(symbol)
    if tick is None or not valid(tick.bid) or not valid(tick.ask) or tick.bid<=0 or tick.ask<tick.bid:
        raise NotReady('No valid bid/ask')
    age=nowms()-int(tick.time_msc)
    if age>max_age or age< -2000:raise NotReady('Stale quote or Windows UTC clock mismatch: %sms'%age)
    return tick

def get_rates(mt5,symbol,tf,period,through,days):
    # Through is a UTC seconds boundary. Exclude incomplete bars.
    x=mt5.copy_rates_range(symbol,tf,datetime.fromtimestamp(through,UTC)-timedelta(days=days),
                           datetime.fromtimestamp(through,UTC))
    if x is None or not len(x):raise NotReady('No historical bars '+str(mt5.last_error()))
    x=x[(x['time']+period)<=through]
    if not len(x):raise NotReady('No closed bars')
    x=x[np.unique(x['time'],return_index=True)[1]]
    return x

def get_signal_quotes(mt5,symbol,bar,close_ms,point):
    # Audit signal OHLC using only ticks available through now.
    raw=mt5.copy_ticks_range(symbol,dt(close_ms-300000),dt(nowms()),mt5.COPY_TICKS_ALL)
    if raw is None or not len(raw):raise NotReady('Signal ticks unavailable')
    raw=raw[(raw['time_msc']>=close_ms-300000)&(raw['time_msc']<=nowms())]
    raw=raw[np.isfinite(raw['bid'])&np.isfinite(raw['ask'])&(raw['bid']>0)&(raw['ask']>=raw['bid'])]
    raw=raw[np.argsort(raw['time_msc'],kind='stable')]
    if not len(raw):raise NotReady('No valid signal ticks')
    ts=raw['time_msc'];j=int(np.searchsorted(ts,close_ms))
    if j>=len(raw):raise NotReady('Waiting for first quote after candle close')
    if ts[j]-close_ms>ENTRY_GAP_MS:raise SafetyStop('First decision quote too late')
    tt=ts[:j];q=raw['bid'][:j]
    if not len(q):raise SafetyStop('Signal candle has no tick data')
    if tt[0]-(close_ms-300000)>SIGNAL_GAP_MS or close_ms-tt[-1]>SIGNAL_GAP_MS or np.any(np.diff(tt)>SIGNAL_GAP_MS):
        raise SafetyStop('Signal quote path gap >60s')
    expected=(bar['open'],bar['high'],bar['low'],bar['close'])
    observed=(q[0],q.max(),q.min(),q[-1])
    if any(abs(float(a)-float(b))>point*.51 for a,b in zip(expected,observed)):
        raise NotReady('Signal bid OHLC mismatch; waiting for history synchronization')
    return int(ts[j]),float(raw['bid'][j]),float(raw['ask'][j])

class MarketReader:
    """Read-only, strategy-facing market data facade; never exposes order_send."""
    def __init__(self,mt5,symbol,info):
        self._mt5=mt5;self._symbol=symbol;self.point=float(info.point)
    def rates(self,frame,period,through,days):
        return get_rates(self._mt5,self._symbol,getattr(self._mt5,'TIMEFRAME_'+frame),period,through,days)
    def signal_quotes(self,bar,close_ms):
        return get_signal_quotes(self._mt5,self._symbol,bar,close_ms,self.point)
    def tick(self):
        return fresh_tick(self._mt5,self._symbol)

def read_setup(mt5,symbol,info,close_ms,diagnostic=None,strategy=None):
    return (strategy or load_strategy('sniper_v1')).evaluate(MarketReader(mt5,symbol,info),close_ms,diagnostic)

class Lock:
    def __init__(self,path):
        self.f=open(path,'a+b')
        try:
            if os.name=='nt':
                import msvcrt
                self.f.seek(0,2)
                if self.f.tell()==0:self.f.write(b'0');self.f.flush()
                self.f.seek(0);msvcrt.locking(self.f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except (OSError,IOError):
            self.f.close();raise SafetyStop('Another bot process holds the account/symbol lock')
    def close(self):
        self.f.close()

class Store:
    def __init__(self,root,telemetry=None):
        self.telemetry=Path(telemetry) if telemetry else None
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.file=self.root/'state.json'
        self.lock=Lock(self.root/'instance.lock')
        if self.file.exists():
            try:self.data=json.loads(self.file.read_text(encoding='utf8'))
            except Exception as e:self.lock.close();raise SafetyStop('State unreadable; do not delete it before checking positions: '+str(e))
        else:self.data=dict(last_bar=0,active=None,pending=None,halt='')
        if not isinstance(self.data,dict) or not all(k in self.data for k in ('last_bar','active','pending','halt')):
            self.lock.close();raise SafetyStop('Invalid state structure; inspect MT5 before repairing')
    def save(self):
        tmp=self.file.with_suffix('.tmp')
        with tmp.open('w',encoding='utf8') as f:
            json.dump(self.data,f,indent=2,default=str);f.flush();os.fsync(f.fileno())
        os.replace(tmp,self.file)
    def log(self,event,**fields):
        rec=dict(utc=stamp(nowms()),event=event,**fields)
        with (self.root/'events.jsonl').open('a',encoding='utf8') as f:
            f.write(json.dumps(rec,default=str)+'\n')
        self.relay(rec)
        print(rec['utc'],event,fields,flush=True)
    def relay(self,rec):
        if self.telemetry is None:return
        try:
            self.telemetry.parent.mkdir(parents=True,exist_ok=True)
            with self.telemetry.open('a',encoding='utf8') as f:f.write(json.dumps(rec,default=str)+'\n')
        except OSError as ex:print('TELEMETRY_WRITE_FAILED:',ex,flush=True)
    def diagnostic(self,close_ms,trace,outcome,verbose=False,**fields):
        # Observational output only. A failure to write this extra file must
        # not interrupt trade protection or change the strategy.
        rec=dict(utc=stamp(nowms()),bar_close_utc=stamp(close_ms),event='BAR_DECISION',
                 outcome=outcome,**fields,**trace)
        counts={}
        for row in trace.get('recent_zones',[])+trace.get('signal_candidates',[]):
            status=row['status'];counts[status]=counts.get(status,0)+1
        summary=', '.join('%s=%s'%(k,v) for k,v in sorted(counts.items()))
        if not summary:
            summary=('NO_RECENT_M15_FVG; latest M15='+trace.get('latest_closed_m15_fvg',{}).get('status','UNKNOWN')
                     if 'recent_zones' in trace else 'NOT_EVALUATED')
        try:
            with (self.root/'decisions.jsonl').open('a',encoding='utf8') as f:
                f.write(json.dumps(rec,default=str)+'\n')
        except OSError as ex:
            print('WARNING: could not write decisions.jsonl:',ex,flush=True)
        self.relay(rec)
        print(rec['utc'],'BAR_DECISION',rec['bar_close_utc'],outcome,summary,
              fields.get('reason','') or '; '.join(r.get('reason','') for r in fields.get('entry_results',[]) if r.get('reason')),flush=True)
        if verbose:
            print('DETAIL:',json.dumps(rec,default=str),flush=True)
    def halt(self,msg):
        self.data['halt']=str(msg);self.save();self.log('HALT_NEW_ENTRIES',reason=str(msg))

class Bot:
    def __init__(self,mt5,args,acct,store):
        self.mt5=mt5;self.a=args;self.symbol=args.symbol;self.store=store
        self.login=int(acct.login);self.server=str(acct.server);self.currency=str(acct.currency)
        self.trade_mode=int(acct.trade_mode);self.is_real=args.mode=='real'
        self.last_notice=0
        self.strategy=load_strategy(getattr(args,'strategy','sniper_v1'))
        self.is_probe=self.strategy.STRATEGY_ID=='execution_probe_v1'
        self.control_file=getattr(args,'control_file',None)
        self.last_control=None;self.last_heartbeat=0
    def control(self):
        if not self.control_file:return 'RUN'
        try:
            doc=json.loads(Path(self.control_file).read_text(encoding='utf8'))
            age=nowms()-int(doc['updated_ms'])
            if age < -5000 or age>15000:return 'PAUSE'
            if doc.get('run_id')!=self.a.run_id:return 'PAUSE'
            return doc['action'] if doc['action'] in ('RUN','PAUSE','DRAIN') else 'PAUSE'
        except (OSError,ValueError,KeyError,TypeError):return 'PAUSE'
    def require_entry_enabled(self):
        if self.control()!='RUN':raise NotReady('Entry paused by worker control or expired dashboard lease')
    def heartbeat(self):
        if nowms()-self.last_heartbeat<15000:return
        self.last_heartbeat=nowms()
        account=None;algo=False
        try:
            ac=self.verify_account(False);term=self.mt5.terminal_info();online=True
            account=account_snapshot(self.mt5,ac)
            algo=bool(ac.trade_allowed and ac.trade_expert and term.trade_allowed and not getattr(term,'tradeapi_disabled',False))
        except NotReady:online=False
        self.store.log('ENGINE_HEARTBEAT',connected=online,account=account,algo_allowed=algo,control=self.control(),
                       active=self.store.data.get('active'),pending=self.store.data.get('pending'),
                       halt=self.store.data.get('halt'))

    def verify_account(self,execute=False):
        m=self.mt5;ac=m.account_info();term=m.terminal_info()
        if ac is None or term is None or not term.connected:raise NotReady('MT5 disconnected')
        if int(ac.login)!=self.login or str(ac.server)!=self.server or int(ac.trade_mode)!=self.trade_mode:
            raise SafetyStop('Account changed; exiting. Reopen bot on intended account.')
        if self.is_probe and (int(ac.trade_mode)!=getattr(m,'ACCOUNT_TRADE_MODE_DEMO',0) or self.a.mode not in ('signals','demo')):
            raise SafetyStop('Execution Test requires a demo account')
        if execute:
            if self.a.mode not in ('demo','real'):raise SafetyStop('Read-only mode cannot execute')
            if not ac.trade_allowed or not ac.trade_expert or not term.trade_allowed or getattr(term,'tradeapi_disabled',False):
                raise NotReady('Algo Trading or external Python trading disabled in terminal/account')
        return ac
    def sym_info(self):
        info=self.mt5.symbol_info(self.symbol)
        if info is None or float(info.trade_tick_size)<=0 or float(info.point)<=0:
            raise NotReady('Missing broker symbol specifications')
        return info
    def owned(self,ps):
        return [p for p in ps if int(p.magic)==MAGIC]
    def match_active(self,p,a):return int(p.ticket)==int(a['ticket']) and int(p.magic)==MAGIC and side_of(self.mt5,p)==a['side']
    def send(self,req,kind,info):
        """One submission. Do not blindly retry uncertain entry, amend or close."""
        self.verify_account(True)
        self.store.log('SEND_'+kind,request=req)
        result=self.mt5.order_send(req)
        self.store.log('RESULT_'+kind,result=str(result))
        return result
    def done(self,r):
        return r is not None and int(r.retcode) in (self.mt5.TRADE_RETCODE_DONE,self.mt5.TRADE_RETCODE_DONE_PARTIAL)
    def history_close(self,a):
        try:
            deals=self.mt5.history_deals_get(position=int(a['identifier']))
            if not deals:self.store.log('CLOSED_HISTORY_UNAVAILABLE',ticket=a['ticket']);return
            profit=sum(float(getattr(v,'profit',0))+float(getattr(v,'commission',0))+
                       float(getattr(v,'swap',0))+float(getattr(v,'fee',0)) for v in deals)
            self.store.log('POSITION_CLOSED',ticket=a['ticket'],deals=len(deals),net_account_currency=profit,
                           currency=self.currency,initial_estimated_risk=a.get('estimated_risk'))
        except Exception as ex:self.store.log('CLOSED_HISTORY_ERROR',reason=str(ex))
    def close_position(self,p,why):
        """Own position only. Verify ticket/magic/direction, never close foreign positions."""
        a=self.store.data.get('active')
        if not a or not self.match_active(p,a):
            self.store.halt('Refusing close on untracked or changed position');return
        if self.store.data.get('pending') and self.store.data['pending'].get('kind')=='close':
            self.store.log('CLOSE_UNCERTAIN',ticket=p.ticket,reason='Prior close request pending: verify manually')
            return
        try:
            self.verify_account(True);info=self.sym_info();tick=fresh_tick(self.mt5,self.symbol)
            req=deal_request(self.mt5,self.symbol,info,-a['side'],p.volume,tick,self.a.max_slippage,
                             'NFVG_EXIT',position=p.ticket)
            req=check_request(self.mt5,req,info)
        except (NotReady,SafetyStop) as ex:
            self.store.log('CLOSE_PRECHECK_FAILED',reason=str(ex),ticket=p.ticket);return
        self.store.data['pending']=dict(kind='close',ticket=int(p.ticket),why=why);self.store.save()
        r=self.send(req,'CLOSE',info)
        if self.done(r):
            # successful partial close may require another close on the remaining volume;
            # wait for actual position state before next iteration
            self.store.data['pending']=dict(kind='close_ack',ticket=int(p.ticket),why=why,volume=float(p.volume),ack_ms=nowms());self.store.save();self.store.log('CLOSE_ACKNOWLEDGED',why=why)
            time.sleep(.6)
        else:
            self.store.halt('Close outcome uncertain/rejected. SL/TP remain if accepted; inspect MT5 immediately.')
    def attach_to_fill(self,p,intent):
        m=self.mt5;info=self.sym_info();a=self.a
        s=int(intent['side']);step=float(info.trade_tick_size)
        if (int(p.magic)!=MAGIC or side_of(m,p)!=s or not str(p.comment).startswith(intent['comment'])
                or int(p.time_msc)<int(intent['submitted_ms'])-3000):
            self.store.halt('Unexpected position identity after submission; inspect MT5');return
        # Persist identity before any subsequent action, including emergency close.
        entry=float(p.price_open);stop=float(intent['stop']);target=float(intent['initial_tp'])
        expiry=self.strategy.policy_deadline(int(p.time_msc),self.strategy.MAX_HOURS,True)
        active=dict(ticket=int(p.ticket),identifier=int(getattr(p,'identifier',p.ticket)),side=s,entry=entry,stop=stop,target=target,
                    deadline_ms=expiry if expiry is not None else nowms(),volume=float(p.volume),
                    comment=intent['comment'],estimated_risk=None,force_close=False,
                    risk_money=float(intent['risk_money']),max_lots=float(intent['max_lots']))
        self.store.data.update(active=active,pending=None);self.store.save()
        try:
            stop,target=protect_prices(s,entry,stop,step,int(info.digits),self.strategy.REWARD_RISK)
            active.update(stop=stop,target=target);self.store.save()
            actual_loss=calc_risk(m,self.symbol,s,p.volume,entry,stop)
            active['estimated_risk']=actual_loss;self.store.save()
            self.store.log('FILL_CONFIRMED',ticket=p.ticket,side='BUY' if s==1 else 'SELL',actual_entry=entry,stop=stop,target=target,
                           volume=float(p.volume),estimated_risk=actual_loss,currency=self.currency)
            if expiry is None or actual_loss>active['risk_money']+1e-8 or p.volume>active['max_lots']+1e-10:
                raise SafetyStop('Actual filled risk/volume or cutoff exceeds the configured limit')
            # Never accept a naked position or altered stop as an ordinary trade.
            if not same_price(p.sl,stop,step):
                raise SafetyStop('Broker did not confirm the requested protective SL')
            if not same_price(p.tp,target,step):
                tick=fresh_tick(m,self.symbol)
                if not valid_protection(s,stop,target,tick,info,True):
                    raise SafetyStop('Actual-fill target violates broker stop/freeze distance')
                req=dict(action=m.TRADE_ACTION_SLTP,symbol=self.symbol,position=int(p.ticket),
                         sl=stop,tp=target,magic=MAGIC)
                req=check_request(m,req,info,False)
                # Persist a known amendment attempt (not an entry retry).
                self.store.data['pending']=dict(kind='amend',ticket=int(p.ticket));self.store.save()
                res=self.send(req,'SLTP',info)
                if not self.done(res):raise SafetyStop('SL/TP amendment not confirmed')
                time.sleep(.25)
            ps=[q for q in positions(m,self.symbol) if self.match_active(q,active)]
            if not ps:
                self.history_close(active);self.store.data.update(active=None,pending=None);self.store.save()
                return
            if len(ps)!=1 or not same_price(ps[0].sl,stop,step) or not same_price(ps[0].tp,target,step):
                raise SafetyStop('Actual 2R SL/TP not verified on the broker position')
            self.store.data['pending']=None;self.store.save()
            self.store.log('PROTECTION_VERIFIED',ticket=p.ticket,sl=stop,tp=target,deadline_utc=stamp(active['deadline_ms']))
        except (NotReady,SafetyStop) as ex:
            active['force_close']=True;self.store.data['pending']=None;self.store.save()
            self.store.halt(str(ex)+'; attempting fail-safe closure')
            ps=[q for q in positions(m,self.symbol) if self.match_active(q,active)]
            if len(ps)==1:self.close_position(ps[0],'PROTECTION_OR_RISK_FAILURE')
    def reconcile(self):
        """Return True if no position/pending/unknown state blocks a new entry."""
        self.verify_account(False);ps=positions(self.mt5,self.symbol);ours=self.owned(ps)
        state=self.store.data;active=state.get('active');pending=state.get('pending')
        if self.a.mode=='signals':return False
        if len(ours)>1:
            if not state.get('halt'):self.store.halt('More than one bot-owned position. Inspect manually.')
            return False
        if pending and pending.get('kind')=='entry':
            if len(ours)==1 and str(ours[0].comment).startswith(pending['comment']):
                self.attach_to_fill(ours[0],pending)
            elif not state.get('halt'):
                self.store.halt('Uncertain entry outcome after restart/submit. Inspect orders/history before clearing.')
            return False
        if active:
            p=next((x for x in ours if self.match_active(x,active)),None)
            if p is None:
                if ours:
                    if not state.get('halt'):self.store.halt('Owned position identity changed. Do not touch automatically.')
                    return False
                self.history_close(active);state.update(active=None,pending=None);self.store.save()
                return False
            if pending and pending.get('kind')=='close_ack':
                if float(p.volume)<float(pending['volume'])-1e-9:
                    active['volume']=float(p.volume);state['pending']=None;self.store.save();pending=None
                else:
                    if nowms()-int(pending['ack_ms'])>10000 and not state.get('halt'):
                        self.store.halt('Close acknowledged but position unchanged; inspect MT5')
                    return False
            if pending and pending.get('kind')=='close':
                # An ambiguous close can otherwise accidentally be submitted twice.
                if not state.get('halt'):self.store.halt('Prior close outcome unclear; verify position manually.')
                return False
            info=self.sym_info();step=float(info.trade_tick_size)
            if abs(float(p.volume)-float(active['volume']))>1e-9:
                # Allow smaller volume only when a timed close is being completed.
                if float(p.volume)<float(active['volume']) and (active.get('force_close') or nowms()>=active['deadline_ms']):
                    active['volume']=float(p.volume);self.store.save()
                else:
                    if not state.get('halt'):self.store.halt('Position volume changed outside bot; inspect manually.')
                    return False
            if pending and pending.get('kind')=='amend':
                if same_price(p.sl,active['stop'],step) and same_price(p.tp,active['target'],step):
                    state['pending']=None;self.store.save()
                else:
                    state['pending']=None;active['force_close']=True;self.store.save()
                    self.store.halt('Interrupted protection amendment; fail-safe close')
            due=nowms()>=int(active['deadline_ms'])
            altered=not same_price(p.sl,active['stop'],step) or not same_price(p.tp,active['target'],step)
            if altered and not active.get('force_close'):
                active['force_close']=True;self.store.save();self.store.halt('Tracked position protection altered or missing')
            if due or active.get('force_close'):
                if nowms()-self.last_notice>=5000:
                    self.last_notice=nowms();self.close_position(p,'TIME_EXIT' if due else 'FAIL_SAFE')
            return False
        if ours:
            if not state.get('halt'):self.store.halt('Untracked bot-magic position found. Inspect manually.')
            return False
        if pending or state.get('halt'):return False
        if ps or pending_orders(self.mt5,self.symbol):return False
        return True
    def make_entry(self,plan,close_ms):
        self.require_entry_enabled()
        m=self.mt5;a=self.a;s=int(plan['direction']);info=self.sym_info()
        # No late entry after the explicitly fixed live window.
        tick=fresh_tick(m,self.symbol);current=int(tick.time_msc)
        if nowms()-close_ms>ENTRY_GAP_MS or current<plan['decision_ms']+(0 if self.is_probe else LATENCY_MS):
            raise NotReady('Entry window expired or execution quote not ready')
        if self.strategy.policy_deadline(current,self.strategy.MAX_HOURS,True) is None:raise NotReady('Daily entry cutoff')
        entry=float(tick.ask if s==1 else tick.bid)
        stop,target=protect_prices(s,entry,plan['raw_stop'],float(info.trade_tick_size),int(info.digits),self.strategy.REWARD_RISK)
        if not valid_protection(s,stop,target,tick,info):raise SafetyStop('Broker stop distance incompatible; skip, do not widen')
        if a.mode=='signals':
            self.store.log('SIGNAL',**plan,entry=entry,sl=stop,tp=target,risk_quote_units=abs(entry-stop))
            return True
        self.verify_account(True)
        if positions(m,self.symbol) or pending_orders(m,self.symbol):raise SafetyStop('Symbol already has a position or active order')
        if float(tick.ask-tick.bid)>a.max_spread:raise SafetyStop('Spread exceeds configured cap')
        order_type=entry_kind(m,s)
        vol,loss=size_volume(m,self.symbol,info,s,entry,stop,a.risk_money,a.max_lots,a.max_slippage)
        if vol<=0:raise SafetyStop('Broker minimum lot exceeds risk or lot cap')
        allowed=int(info.trade_mode)
        # MT5 symbol trade modes: FULL=4, LONGONLY=1, SHORTONLY=2.
        if allowed!=4 and allowed!=(1 if s==1 else 2):raise SafetyStop('Symbol does not permit this entry direction')
        comment=self.strategy.COMMENT_PREFIX+str(close_ms//1000)+('B' if s==1 else 'S')
        req=deal_request(m,self.symbol,info,s,vol,tick,a.max_slippage,comment,sl=stop,tp=target)
        req=check_request(m,req,info)
        # Verify fresh current quote after validation and avoid submitting stale plan.
        q=fresh_tick(m,self.symbol)
        if nowms()-close_ms>ENTRY_GAP_MS or float(q.ask-q.bid)>a.max_spread or abs(float(q.ask if s==1 else q.bid)-entry)>a.max_slippage:
            raise SafetyStop('Quote moved or expired during order validation')
        if not valid_protection(s,stop,target,q,info):raise SafetyStop('Protective levels no longer valid at current quote')
        # Recheck monetary cap at the CURRENT quote with an adverse fill buffer.
        qentry=float(q.ask if s==1 else q.bid)
        if calc_risk(m,self.symbol,s,vol,qentry+s*a.max_slippage,stop)>a.risk_money+1e-8:
            raise SafetyStop('Current estimated risk exceeds cap')
        self.verify_account(True)
        if positions(m,self.symbol) or pending_orders(m,self.symbol):raise SafetyStop('Position appeared before submission')
        if nowms()-close_ms>ENTRY_GAP_MS:raise SafetyStop('Order window expired before submission')
        self.require_entry_enabled()
        intent=dict(kind='entry',comment=comment,side=s,stop=stop,initial_tp=target,volume=vol,
                    risk_money=a.risk_money,max_lots=a.max_lots,close_ms=close_ms,
                    requested_entry=entry,submitted_ms=nowms())
        self.store.data['pending']=intent;self.store.save()
        self.store.log('ENTRY_INTENT',**plan,entry=entry,sl=stop,tp=target,volume=vol,estimated_risk=loss)
        r=self.send(req,'ENTRY',info)
        # Reconcile actual server position, even on a surprising response.
        if not self.done(r):self.store.halt('Entry not positively acknowledged. Checking server; never resubmit automatically.')
        for _ in range(8):
            self.verify_account(False)
            own=self.owned(positions(m,self.symbol))
            if len(own)==1 and str(own[0].comment).startswith(comment):
                self.attach_to_fill(own[0],intent);return True
            if len(own)>1:break
            time.sleep(.25)
        self.store.halt('Submission could not be uniquely matched to an open position; manually reconcile.')
        return True
    def run_probe(self):
        """One synthetic attempt per minute, at most three per managed run.
        The normal order/protection/reconciliation path remains the sole executor.
        """
        state=self.store.data
        if state.get('probe',{}).get('run_id')!=self.a.run_id:
            state['probe']=dict(run_id=self.a.run_id,attempts=0,next_ms=nowms()+self.strategy.INTERVAL_MS,complete=False)
            self.store.save()
        probe=state['probe'];last_reason=''
        while True:
            try:
                self.verify_account(False)
                ready=True if self.a.mode=='signals' else self.reconcile()
                action=self.control()
                if action!=self.last_control:
                    self.last_control=action;self.store.log('CONTROL_STATE',action=action)
                self.heartbeat()
                if action=='DRAIN' and ready:
                    self.store.log('DRAINED',reason='No test position or pending order outstanding')
                    return
                if probe['attempts']>=self.strategy.MAX_ATTEMPTS:
                    if ready and not probe['complete']:
                        probe['complete']=True;self.store.save()
                        self.store.log('PROBE_COMPLETE',attempts=probe['attempts'],reason='Synthetic test completed; drain and stop to repeat')
                elif nowms()>=probe['next_ms']:
                    probe['next_ms']=nowms()+self.strategy.INTERVAL_MS
                    self.store.save()
                    if not ready or action!='RUN':
                        self.store.log('PROBE_BLOCKED',reason=state.get('halt') or ('Entry paused by control or lease' if action!='RUN' else 'Existing exposure or reconciliation required'))
                    else:
                        # Persist attempt BEFORE generating/submitting, never catch up missed intervals.
                        probe['attempts']+=1;self.store.save()
                        when=nowms()
                        try:
                            tick=fresh_tick(self.mt5,self.symbol)
                            plan=self.strategy.synthetic_plan(tick,self.sym_info())
                            self.store.log('PROBE_SIGNAL',attempt=probe['attempts'],**plan)
                            self.make_entry(plan,when)
                        except (NotReady,SafetyStop) as ex:
                            self.store.log('PROBE_SKIPPED',attempt=probe['attempts'],reason=str(ex))
                            if state.get('pending') or state.get('active'):
                                self.store.halt(str(ex));raise
                last_reason=''
                time.sleep(POLL)
            except NotReady as ex:
                if str(ex)!=last_reason:
                    self.store.log('WAIT',reason=str(ex));last_reason=str(ex)
                time.sleep(.5)

    def run(self):
        if self.is_probe:return self.run_probe()
        state=self.store.data;last_reason=''
        trace={};trace_bar=0
        while True:
            try:
                ready=True if self.a.mode=='signals' else self.reconcile()
                action=self.control()
                if action!=self.last_control:
                    self.last_control=action;self.store.log('CONTROL_STATE',action=action)
                self.heartbeat()
                if action=='DRAIN' and ready:
                    self.store.log('DRAINED',reason='No bot positions/orders outstanding; exiting worker cleanly')
                    return
                can_enter=ready and action=='RUN'
                close_ms=(nowms()//300000)*300000
                if trace_bar and trace_bar!=close_ms and trace_bar>state['last_bar']:
                    # A connection/data wait may have spanned the entire entry
                    # window; do not claim that the candle was evaluated.
                    self.store.diagnostic(trace_bar,trace,'ENTRY_WINDOW_EXPIRED',self.a.verbose,
                                          reason=last_reason or 'No evaluation completed before deadline')
                    trace={};trace_bar=0
                if not can_enter:
                    # A bar while the bot is busy must not be entered retrospectively.
                    if close_ms>state['last_bar']:
                        state['last_bar']=close_ms;self.store.save()
                        reason=('CONTROL_'+action if action!='RUN' else 'HALTED: '+state['halt'] if state.get('halt') else
                                'BOT_POSITION_ACTIVE' if state.get('active') else
                                'PENDING_ORDER_RECONCILIATION' if state.get('pending') else
                                'SYMBOL_OCCUPIED_OR_RECONCILIATION_IN_PROGRESS')
                        self.store.diagnostic(close_ms,{},'ENTRY_BLOCKED',self.a.verbose,reason=reason)
                elif close_ms>state['last_bar'] and nowms()-close_ms<=ENTRY_GAP_MS:
                    if trace_bar!=close_ms:trace={}
                    trace_bar=close_ms
                    self.verify_account(False)
                    tick=fresh_tick(self.mt5,self.symbol)
                    if tick.time_msc<close_ms:raise NotReady('Waiting for live quote after M5 close')
                    trace={}
                    try:
                        plans=read_setup(self.mt5,self.symbol,self.sym_info(),close_ms,trace,self.strategy)
                    except SafetyStop as ex:
                        self.store.diagnostic(close_ms,trace,'SAFETY_STOP',self.a.verbose,reason=str(ex))
                        raise
                    # Persist processed bar BEFORE any possible order submission.
                    state['last_bar']=close_ms;self.store.save()
                    entry_results=[];outcome='NO_SIGNAL'
                    if plans:
                        outcome='ENTRY_SKIPPED'
                        for p in plans:
                            try:
                                if self.make_entry(p,close_ms):
                                    outcome='SIGNAL_REPORTED' if self.a.mode=='signals' else 'ENTRY_WORKFLOW_HANDLED'
                                    entry_results.append(dict(side=p['side'],status=outcome))
                                    break
                            except NotReady as ex:
                                self.store.log('SIGNAL_SKIPPED',reason=str(ex),bar_close_utc=stamp(close_ms))
                                entry_results.append(dict(side=p['side'],status='SKIPPED',reason=str(ex)))
                            except SafetyStop as ex:
                                entry_results.append(dict(side=p['side'],status='SKIPPED',reason=str(ex)))
                                if state.get('pending') or state.get('active'):
                                    self.store.halt(str(ex))
                                    self.store.diagnostic(close_ms,trace,'SAFETY_STOP',self.a.verbose,
                                                          reason=str(ex),entry_results=entry_results)
                                    raise
                                self.store.log('SIGNAL_SKIPPED',reason=str(ex),bar_close_utc=stamp(close_ms))
                    elif self.a.verbose:self.store.log('NO_SIGNAL',bar_close=stamp(close_ms))
                    self.store.diagnostic(close_ms,trace,outcome,self.a.verbose,entry_results=entry_results)
                    trace={};trace_bar=0;last_reason=''
                elif close_ms>state['last_bar'] and nowms()-close_ms>ENTRY_GAP_MS:
                    state['last_bar']=close_ms;self.store.save()
                    self.store.diagnostic(close_ms,trace if trace_bar==close_ms else {},
                                          'ENTRY_WINDOW_EXPIRED',self.a.verbose,
                                          reason=last_reason if trace_bar==close_ms and last_reason else
                                          'Bot was not ready within the entry window')
                    trace={};trace_bar=0
                time.sleep(POLL if can_enter else .5)
            except NotReady as ex:
                if str(ex)!=last_reason:
                    self.store.log('WAIT',reason=str(ex));last_reason=str(ex)
                time.sleep(.5)

def validate_args(mt5,a,acct):
    if getattr(a,'strategy','sniper_v1')=='execution_probe_v1':
        strategy=load_strategy('execution_probe_v1')
        if a.mode not in ('signals','demo') or int(acct.trade_mode)!=getattr(mt5,'ACCOUNT_TRADE_MODE_DEMO',0):
            raise SafetyStop('Execution Test requires a demo account')
        if not getattr(a,'run_id',None) or not getattr(a,'control_file',None):
            raise SafetyStop('Execution Test requires a managed dashboard run')
        if a.mode=='demo' and (a.max_lots is None or a.risk_money is None or a.max_lots>strategy.MAX_LOTS or a.risk_money>strategy.MAX_RISK):
            raise SafetyStop('Execution Test limit: 0.01 lots and 5 account-currency units')
    if a.mode=='signals':return
    mode=int(acct.trade_mode)
    if a.mode=='demo' and mode!=getattr(mt5,'ACCOUNT_TRADE_MODE_DEMO',0):
        raise SafetyStop('Demo execution refused on non-demo account')
    if a.mode=='real':
        if mode!=getattr(mt5,'ACCOUNT_TRADE_MODE_REAL',2):
            raise SafetyStop('Real execution requires a real account')
        if not a.confirm_real or a.account is None or not a.server:
            raise SafetyStop('Real execution requires --confirm-real, --account and --server')
        if int(acct.login)!=a.account or str(acct.server)!=a.server:
            raise SafetyStop('Specified login/server do not match the active MT5 account')
    elif (a.account is not None and int(acct.login)!=a.account) or (a.server and str(acct.server)!=a.server):
        raise SafetyStop('Demo account number/server mismatch')
    if int(acct.margin_mode)!=getattr(mt5,'ACCOUNT_MARGIN_MODE_RETAIL_HEDGING',2):
        raise SafetyStop('Execution requires an MT5 hedging account; netting is unsupported')
    for k in ('risk_money','max_lots','max_spread','max_slippage'):
        v=getattr(a,k)
        if v is None or not valid(v) or v<=0:raise SafetyStop('Execution requires positive --'+k.replace('_','-'))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--strategy',default='sniper_v1',choices=['sniper_v1','execution_probe_v1'])
    p.add_argument('--run-id',help='Immutable control-plane run ID')
    p.add_argument('--control-file',help='Local expiring control lease written by supervisor')
    p.add_argument('--telemetry-file',help='Local append-only run telemetry spool')
    p.add_argument('--mode',choices=['signals','demo','real'],default='signals')
    p.add_argument('--symbol',default='XAUUSDm',help='Exact MT5 gold symbol, e.g. XAUUSDm or XAUUSD')
    p.add_argument('--account',type=int,help='Explicit account login for real mode')
    p.add_argument('--server',help='Exact MT5 server name for real mode')
    p.add_argument('--risk-money',type=float,help='Maximum estimated initial risk in ACCOUNT currency, including buffer')
    p.add_argument('--max-lots',type=float,help='User-selected absolute volume cap')
    p.add_argument('--max-spread',type=float,help='Maximum entry spread in gold quote price units')
    p.add_argument('--max-slippage',type=float,help='Entry estimate buffer and requested price deviation, quote units')
    p.add_argument('--confirm-real',action='store_true',help='Explicitly arm real mode; interactive confirmation also required')
    p.add_argument('--clear-halt',action='store_true',help='Clear uncertain state only after verifying MT5 position/order/history')
    p.add_argument('--terminal',help='Optional absolute terminal64.exe path')
    p.add_argument('--probe',action='store_true',help='Print account/symbol capabilities; no orders')
    p.add_argument('--self-test',action='store_true',help='Run local mock tests; no MT5 connection or orders')
    p.add_argument('--verbose',action='store_true',help='Print full per-candle diagnostic records; concise summaries and decisions.jsonl are always enabled')
    a=p.parse_args()
    if a.self_test:tests();return
    if bool(a.control_file)!=bool(a.run_id):p.error('--control-file and --run-id must be supplied together')
    if a.symbol.upper() not in ('XAUUSD','XAUUSDM','XAUUSDC'):
        p.error('Specify an exact supported gold symbol (XAUUSD, XAUUSDm or XAUUSDc)')
    import MetaTrader5 as mt5
    if not (mt5.initialize(a.terminal) if a.terminal else mt5.initialize()):
        raise SystemExit('MT5 initialize failed: '+str(mt5.last_error()))
    st=None
    try:
        acct=mt5.account_info();term=mt5.terminal_info()
        if acct is None or term is None:raise SafetyStop('No account/terminal context')
        if a.probe:
            print('Available gold symbols:',[x.name for x in (mt5.symbols_get(group='*XAUUSD*') or [])],flush=True)
        if not mt5.symbol_select(a.symbol,True):raise SafetyStop('Cannot select symbol '+a.symbol)
        info=mt5.symbol_info(a.symbol)
        if info is None:raise SafetyStop('Missing symbol specifications')
        print('ACCOUNT:',acct.login,'SERVER:',acct.server,'MODE:',acct.trade_mode,'CURRENCY:',acct.currency,
              'MARGIN MODE:',acct.margin_mode,'SYMBOL:',a.symbol,flush=True)
        print('LOT min/step/max:',info.volume_min,info.volume_step,info.volume_max,
              'point:',info.point,'tick size:',info.trade_tick_size,
              'stops/freeze:',info.trade_stops_level,info.trade_freeze_level,
              'fill policy flags:',info.filling_mode,'execution:',info.trade_exemode,
              'algo allowed:',getattr(term,'trade_allowed',False),
              'trade API disabled:',getattr(term,'tradeapi_disabled',False),flush=True)
        tick=mt5.symbol_info_tick(a.symbol)
        if tick:print('CURRENT BID/ASK:',tick.bid,tick.ask,'spread:',round(tick.ask-tick.bid,6),flush=True)
        if a.probe:return
        if a.account is not None and int(acct.login)!=a.account or a.server and str(acct.server)!=a.server:
            raise SafetyStop('Selected account identity does not match the terminal')
        validate_args(mt5,a,acct)
        if a.mode=='real':
            print('REAL ACCOUNT: ORDERS CAN LOSE MONEY. Estimated risk is not a guarantee. '
                  'Only this bot manages its own positions. Type the exact phrase to arm.')
            phrase='LIVE '+str(acct.login)+' '+str(acct.server)
            if a.control_file:
                if os.getenv('SOROS_REAL_ARM','')!=phrase:raise SafetyStop('Local real execution arm is missing')
                for arg,env in ((a.risk_money,'SOROS_REAL_MAX_RISK'),(a.max_lots,'SOROS_REAL_MAX_LOTS')):
                    try:cap=float(os.environ[env])
                    except (KeyError,ValueError):raise SafetyStop('Missing local real trading ceiling') from None
                    if not valid(cap) or cap<=0 or arg>cap:raise SafetyStop('Account local risk/lot ceiling exceeded')
            elif input('Type '+phrase+': ').strip()!=phrase:raise SafetyStop('Real execution not armed')
        safe_server=''.join(c if c.isalnum() or c in '-_' else '_' for c in str(acct.server))
        # Stable lock/state across restarts and arbitrary working directories.
        suffix=('probe_signals' if a.strategy=='execution_probe_v1' else 'signals') if a.mode=='signals' else 'execution'
        root=Path.home()/'nested_fvg_bot'/('%s_%s_%s_%s'%(acct.login,safe_server,a.symbol,suffix))
        st=Store(root,a.telemetry_file)
        if a.control_file and a.mode!='signals':
            old_run=st.data.get('managed_run_id')
            if (st.data.get('active') or st.data.get('pending')) and old_run!=a.run_id:
                raise SafetyStop('Previous run owns a position or uncertain order; reconcile it before starting a new run')
            st.data['managed_run_id']=a.run_id;st.save()
        bot=Bot(mt5,a,acct,st)
        bot.verify_account(False)
        if not a.control_file and a.mode!='signals':bot.verify_account(True)
        if a.clear_halt:
            if a.mode=='signals' or positions(mt5,a.symbol) or pending_orders(mt5,a.symbol):
                raise SafetyStop('Cannot clear execution state while symbol has positions/orders')
            if input('Verify MT5 history manually first. Type CLEAR to accept and clear halt: ')!='CLEAR':
                raise SafetyStop('State not cleared')
            st.data.update(halt='',pending=None,active=None,last_bar=(nowms()//300000)*300000);st.save()
        st.log('START',mode=a.mode,model=getattr(bot.strategy,'MODEL_VERSION',MODEL),strategy=a.strategy,run_id=a.run_id,symbol=a.symbol,account_currency=acct.currency,
               state_folder=str(root),risk_money=a.risk_money,max_lots=a.max_lots,max_spread=a.max_spread,
               max_slippage=a.max_slippage,warning='Keep MT5 and bot running for timed exit; no true risk guarantee')
        if st.data.get('halt'):st.log('EXISTING_HALT',reason=st.data['halt'])
        bot.run()
    except KeyboardInterrupt:
        print('Stopped. Broker-accepted SL/TP remain; timed exits need this bot running.',flush=True)
    except (SafetyStop,NotReady) as ex:
        if st:st.log('ENGINE_STOPPED',reason=str(ex))
        print('STOPPED:',ex,flush=True)
        raise SystemExit(1)
    finally:
        if st:st.lock.close()
        mt5.shutdown()


def tests():
    """Offline execution simulations. These never import MetaTrader5 or send orders."""
    import tempfile
    from contextlib import redirect_stdout
    from io import StringIO
    class FakeMT5:
        ORDER_TYPE_BUY=POSITION_TYPE_BUY=0
        ORDER_TYPE_SELL=POSITION_TYPE_SELL=1
        ORDER_FILLING_FOK=0;ORDER_FILLING_IOC=1
        TRADE_ACTION_DEAL=1;TRADE_ACTION_SLTP=6
        TRADE_RETCODE_DONE=10009;TRADE_RETCODE_DONE_PARTIAL=10010
        SYMBOL_TRADE_EXECUTION_MARKET=2
        ACCOUNT_TRADE_MODE_DEMO=0;ACCOUNT_TRADE_MODE_REAL=2
        ACCOUNT_MARGIN_MODE_RETAIL_HEDGING=2
        def __init__(self,mode=0):
            self.ac=SimpleNamespace(login=4321,server='Fake-Demo' if mode==0 else 'Fake-Real',
                                    currency='USD',trade_mode=mode,margin_mode=2,
                                    trade_allowed=True,trade_expert=True)
            self.term=SimpleNamespace(connected=True,trade_allowed=True,tradeapi_disabled=False)
            self.info=SimpleNamespace(point=.01,trade_tick_size=.01,digits=2,
                    volume_min=.01,volume_step=.01,volume_max=100.,volume_limit=0.,
                    trade_stops_level=20,trade_freeze_level=10,filling_mode=3,
                    trade_exemode=2,trade_mode=4)
            self.ps=[];self.orders=[];self.sent=[];self.uncertain=False
            self.reject_fok=False;self.fill_shift=.10;self.omit_sl=False
        def account_info(self):return self.ac
        def terminal_info(self):return self.term
        def symbol_info(self,s):return self.info
        def symbol_info_tick(self,s):return SimpleNamespace(bid=2000.,ask=2000.2,time_msc=nowms())
        def positions_get(self,**kw):return tuple(self.ps)
        def orders_get(self,**kw):return tuple(self.orders)
        def history_deals_get(self,**kw):return ()
        def last_error(self):return (1,'fake')
        def order_calc_profit(self,t,s,vol,entry,exit):
            return (exit-entry)*(1 if t==0 else -1)*vol*100
        def order_check(self,q):
            return SimpleNamespace(retcode=10030 if self.reject_fok and q.get('type_filling')==self.ORDER_FILLING_FOK else 0)
        def order_send(self,q):
            self.sent.append(dict(q))
            if self.uncertain:return None
            if q['action']==self.TRADE_ACTION_SLTP:
                p=next(p for p in self.ps if p.ticket==q['position'])
                p.sl=q['sl'];p.tp=q['tp']
            elif 'position' in q:
                self.ps=[p for p in self.ps if p.ticket!=q['position']]
            else:
                side=1 if q['type']==self.ORDER_TYPE_BUY else -1
                fill=(2000.2 if side==1 else 2000.)+side*self.fill_shift
                self.ps.append(SimpleNamespace(ticket=100,identifier=100,magic=q['magic'],type=q['type'],
                     comment=q['comment'],price_open=round(fill,2),volume=q['volume'],
                     time_msc=nowms(),sl=0. if self.omit_sl else q['sl'],tp=q['tp']))
            return SimpleNamespace(retcode=self.TRADE_RETCODE_DONE)
    def args(mode='demo'):
        return SimpleNamespace(symbol='XAUUSDm',mode=mode,account=4321,server='Fake-Demo' if mode=='demo' else 'Fake-Real',
                 confirm_real=True,risk_money=12.,max_lots=.05,max_spread=.5,max_slippage=.2)
    def rejects(fn):
        try:fn()
        except SafetyStop:return
        raise AssertionError('Expected SafetyStop')
    old_now=globals()['nowms'];old_sleep=time.sleep
    fixed=int(datetime(2026,12,17,10,5,tzinfo=UTC).timestamp()*1000)+500
    globals()['nowms']=lambda:fixed
    time.sleep=lambda _:None
    plan=dict(direction=1,decision_ms=fixed-300,raw_stop=1998.5,side='BUY')
    close_ms=fixed//300000*300000
    results=[]
    def check(name,fn):
        with redirect_stdout(StringIO()):fn()
        results.append(name);print('PASS:',name,flush=True)
    def t_prices():
        assert protect_prices(1,2000.2,1998.5,.01,2)==(1998.5,2003.6)
        a,b=protect_prices(-1,2000.,2001.5,.01,2)
        assert a==2001.5 and b==1997.
        rejects(lambda:protect_prices(1,2000.,2001.,.01,2))
        assert policy_deadline(fixed,8,True)==fixed+8*3600000
        late=int(datetime(2026,12,17,20,31,tzinfo=UTC).timestamp()*1000)
        assert policy_deadline(late,8,True) is None
    def t_accounts():
        m=FakeMT5();a=args();validate_args(m,a,m.ac)
        m.ac.trade_mode=2;rejects(lambda:validate_args(m,a,m.ac))
        r=FakeMT5(2);a=args('real');validate_args(r,a,r.ac)
        a.confirm_real=False;rejects(lambda:validate_args(r,a,r.ac))
        a.confirm_real=True;a.account=999;rejects(lambda:validate_args(r,a,r.ac))
        a.account=4321;r.ac.margin_mode=0;rejects(lambda:validate_args(r,a,r.ac))
    def t_size():
        m=FakeMT5();v,loss=size_volume(m,'XAUUSDm',m.info,1,2000.2,1998.5,12.,.05,.2)
        assert v==.05 and 0<loss<=12.
        v,loss=size_volume(m,'XAUUSDm',m.info,1,2000.2,1998.5,.01,.05,.2)
        assert v==0.
        m.reject_fok=True
        assert check_request(m,{'action':1},m.info)['type_filling']==m.ORDER_FILLING_IOC
        assert not m.sent
    def t_no_orders():
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5(2);a=args('signals');s=Store(td)
            try:
                b=Bot(m,a,m.ac,s);b.make_entry(plan,close_ms)
                assert not m.sent
                rejects(lambda:b.send({},'ENTRY',m.info))
            finally:s.lock.close()
    def t_roundtrip(mode='demo',side=1):
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5(2 if mode=='real' else 0);a=args(mode);s=Store(td)
            try:
                b=Bot(m,a,m.ac,s);assert b.reconcile()
                p=dict(plan,direction=side,side='SELL' if side==-1 else 'BUY',
                       raw_stop=2001.5 if side==-1 else 1998.5)
                assert b.make_entry(p,close_ms)
                assert len(m.ps)==1 and len(m.sent)==2
                assert m.sent[0]['action']==m.TRADE_ACTION_DEAL and 'sl' in m.sent[0] and 'tp' in m.sent[0]
                assert m.sent[1]['action']==m.TRADE_ACTION_SLTP
                pos=m.ps[0]
                assert abs(side*(pos.tp-pos.price_open)-2*side*(pos.price_open-pos.sl))<=.011
                assert s.data['active'] and not s.data['pending'] and not s.data['halt']
                assert not b.reconcile() and len(m.sent)==2
                # Independent lock blocks concurrent processes/instances.
                rejects(lambda:Store(td))
                s.lock.close();s=Store(td);b=Bot(m,a,m.ac,s)
                assert not b.reconcile() and len(m.sent)==2
                s.data['active']['deadline_ms']=fixed-1;s.save()
                b.reconcile();assert len(m.sent)==3 and m.sent[-1]['position']==100
                b.reconcile();assert not m.ps and not s.data['active'] and not s.data['pending']
                assert b.reconcile()
            finally:s.lock.close()
    def t_unknown():
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5();m.uncertain=True;s=Store(td)
            try:
                b=Bot(m,args(),m.ac,s);b.make_entry(plan,close_ms)
                assert len(m.sent)==1 and s.data['pending'] and s.data['halt']
                assert not b.reconcile() and len(m.sent)==1
            finally:s.lock.close()
    def t_no_sl():
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5();m.omit_sl=True;s=Store(td)
            try:
                b=Bot(m,args(),m.ac,s);b.make_entry(plan,close_ms)
                assert len(m.sent)==2 and m.sent[-1]['position']==100
                assert s.data['halt'] and not m.ps
                b.reconcile();assert not s.data['active'] and not b.reconcile()
            finally:s.lock.close()
    def t_bad_fill():
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5();m.fill_shift=10.;s=Store(td)
            try:
                b=Bot(m,args(),m.ac,s);b.make_entry(plan,close_ms)
                assert len(m.sent)==2 and m.sent[-1]['position']==100
                assert s.data['halt'] and not m.ps
            finally:s.lock.close()
    def t_foreign():
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5();s=Store(td)
            try:
                b=Bot(m,args(),m.ac,s);m.ps=[SimpleNamespace(magic=12345)]
                assert not b.reconcile()
                rejects(lambda:b.make_entry(plan,close_ms))
                assert not m.sent
                m.ps=[];m.ac.login=5678
                rejects(lambda:b.verify_account(True))
            finally:s.lock.close()
    def t_trace():
        # The same historic generator, with and without instrumentation.
        n=120;times=np.arange(n,dtype=np.int64)*300+int(close_ms//1000)-n*300
        b=np.zeros(n,dtype=[('time','i8'),('open','f8'),('high','f8'),('low','f8'),('close','f8')])
        b['time']=times;b['open']=100.;b['high']=101.;b['low']=99.;b['close']=100.5
        d={}
        assert list(nested_signals(b,.01,d))==list(nested_signals(b,.01))
        assert d['latest_m5_fvg']['status']=='DISPLACEMENT_TOO_SMALL'
        assert 'latest_closed_m15_fvg' in d and 'recent_zones' in d
        with tempfile.TemporaryDirectory() as td:
            store=Store(td)
            try:
                store.diagnostic(close_ms,d,'NO_SIGNAL')
                row=json.loads((Path(td)/'decisions.jsonl').read_text())
                assert row['outcome']=='NO_SIGNAL' and row['bar_close_utc']==stamp(close_ms)
                assert row['latest_m5_fvg']['status']=='DISPLACEMENT_TOO_SMALL'
            finally:store.lock.close()
    def t_trace_rejections():
        from unittest.mock import patch
        mod=sys.modules[__name__];strategy=load_strategy('sniper_v1')
        m=FakeMT5()
        m.TIMEFRAME_M5=5;m.TIMEFRAME_H1=60;m.TIMEFRAME_H4=240
        b=np.array([(close_ms//1000-300,2000.,2001.,1998.,2000.5)],
                   dtype=[('time','i8'),('open','f8'),('high','f8'),('low','f8'),('close','f8')])
        ev=dict(i=0,side=1,stop=1998.5,target=None,overlap_low=1999.,overlap_high=2000.,
                m15_low=1998.,m15_high=2001.,m5_low=1999.,m5_high=2000.,
                m15_known=close_ms//1000-900,m5_known=close_ms//1000-900,
                touch=close_ms//1000-300,scale=1.)
        with patch.object(mod,'get_rates',return_value=b),patch.object(mod,'get_signal_quotes',return_value=(fixed-300,2000.,2000.2)),patch.object(strategy,'bias_timeline',return_value=([],[])),patch.object(strategy,'context_at',return_value={'bias':'BUY'}):
            cases=[(dict(ev,m5_low=1997.),'M5_NOT_FULLY_CONTAINED',False),
                   (dict(ev,side=-1,stop=2002.),'SELL_HTF_NOT_BEARISH',False),
                   (dict(ev,stop=2001.),'STOP_WRONG_SIDE_OF_ENTRY',False),
                   (ev,'STRATEGY_PASSED',True)]
            for e,expected,passed in cases:
                d={}
                with patch.object(strategy,'nested_signals',return_value=iter([e])):
                    result=read_setup(m,'XAUUSDm',m.info,close_ms,d)
                assert bool(result)==passed
                assert d['signal_candidates'][0]['status']==expected
    def t_probe_roundtrip(side):
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5();a=args();a.strategy='execution_probe_v1';a.run_id='probe-1';a.control_file=str(Path(td)/'lease.json')
            a.max_lots=.01;a.risk_money=3.
            Path(a.control_file).write_text(json.dumps(dict(run_id=a.run_id,action='RUN',updated_ms=fixed)))
            validate_args(m,a,m.ac)
            s=Store(td)
            try:
                b=Bot(m,a,m.ac,s);p=b.strategy.synthetic_plan(m.symbol_info_tick(a.symbol),m.info,side)
                assert p['synthetic'] and b.make_entry(p,fixed)
                assert len(m.ps)==1 and m.ps[0].volume==.01 and m.ps[0].comment.startswith('TEST')
                assert m.ps[0].sl>0 and m.ps[0].tp>0 and s.data['active']['deadline_ms']==fixed+30000
                assert not s.data['halt']
                s.data['active']['deadline_ms']=fixed-1;s.save()
                b.reconcile();b.reconcile()
                assert not m.ps and not s.data['active'] and b.reconcile()
                m.ac.trade_mode=2
                rejects(lambda:validate_args(m,a,m.ac))
                rejects(lambda:b.verify_account(True))
                assert len([x for x in m.sent if 'position' not in x and x['action']==m.TRADE_ACTION_DEAL])==1
            finally:s.lock.close()
    def t_probe_schedule():
        with tempfile.TemporaryDirectory() as td:
            m=FakeMT5();a=args('signals');a.strategy='execution_probe_v1';a.run_id='probe-signal'
            a.control_file=str(Path(td)/'lease.json')
            s=Store(td)
            prior_now,prior_sleep=globals()['nowms'],time.sleep
            clock=[fixed]
            globals()['nowms']=lambda:clock[0]
            def advance(_):
                clock[0]+=15000
                if clock[0]>fixed+600000:raise AssertionError('Synthetic test failed to stop after cap')
            time.sleep=advance
            try:
                b=Bot(m,a,m.ac,s);b.heartbeat=lambda:None
                b.control=lambda:'DRAIN' if s.data.get('probe',{}).get('complete') else 'RUN'
                b.run()
                rows=[json.loads(x) for x in (Path(td)/'events.jsonl').read_text().splitlines()]
                assert [x['event'] for x in rows].count('PROBE_SIGNAL')==3
                assert [x['event'] for x in rows].count('SIGNAL')==3
                assert [x['event'] for x in rows].count('PROBE_COMPLETE')==1
                assert rows[-1]['event']=='DRAINED' and not m.sent
                # Restarting the same run does not reset the attempt cap.
                s.lock.close();s=Store(td);b=Bot(m,a,m.ac,s);b.heartbeat=lambda:None;b.control=lambda:'DRAIN';b.run()
                assert s.data['probe']['attempts']==3
            finally:
                globals()['nowms']=prior_now;time.sleep=prior_sleep;s.lock.close()
    try:
        check('structural SL, 2R and UTC exit cutoff',t_prices)
        check('demo/real identity, explicit opt-in and hedging guards',t_accounts)
        check('risk sizing, minimum lot rejection, fill-policy validation',t_size)
        check('signals cannot submit orders on a real account',t_no_orders)
        check('mock demo BUY, actual-fill 2R, restart and timed close',lambda:t_roundtrip('demo',1))
        check('mock real SELL, actual-fill 2R, restart and timed close',lambda:t_roundtrip('real',-1))
        check('ambiguous entry stops further submissions',t_unknown)
        check('missing protective SL triggers fail-safe close',t_no_sl)
        check('excess actual risk triggers fail-safe close',t_bad_fill)
        check('foreign position and account-change protection',t_foreign)
        check('per-candle diagnostics and JSON log persistence',t_trace)
        check('containment, HTF, stop rejection and eligible-signal explanations',t_trace_rejections)
        check('synthetic demo BUY, protective SL/TP and timed exit',lambda:t_probe_roundtrip(1))
        check('synthetic demo SELL, protective SL/TP and timed exit',lambda:t_probe_roundtrip(-1))
        check('three bounded synthetic tracking attempts, restart and drain without orders',t_probe_schedule)
    finally:
        globals()['nowms']=old_now;time.sleep=old_sleep
    print('%d/%d offline checks passed. NO MT5 connection or broker orders were made.'%(len(results),15))

if __name__=='__main__':
    main()
