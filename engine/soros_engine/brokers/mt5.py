"""MT5 order request construction and account position queries. No implicit sends."""
import math
from ..core.common import SafetyStop, NotReady
from ..core.risk import entry_kind
MAGIC=26012191
def filling_options(mt5,info):
    # FOK first, IOC second. Never RETURN: it can leave a residual active order.
    flags=int(info.filling_mode);execution=int(info.trade_exemode)
    instant_or_request=execution in (getattr(mt5,'SYMBOL_TRADE_EXECUTION_REQUEST',0),
                                     getattr(mt5,'SYMBOL_TRADE_EXECUTION_INSTANT',1))
    opts=[]
    if instant_or_request or flags&1:opts.append(mt5.ORDER_FILLING_FOK)
    if instant_or_request or flags&2:opts.append(mt5.ORDER_FILLING_IOC)
    if not opts:raise SafetyStop('No supported FOK/IOC market execution policy')
    return opts

def check_request(mt5,req,info,deal=True):
    # order_check has no execution side effect. Choose permitted fill policy
    # using validation alone; never retry a submitted entry with another policy.
    opts=filling_options(mt5,info) if deal else (None,)
    errors=[]
    for f in opts:
        q=dict(req)
        if f is not None:q['type_filling']=f
        result=mt5.order_check(q)
        if result is not None and int(result.retcode)==0:return q
        errors.append(str(result) if result is not None else str(mt5.last_error()))
    raise NotReady('order_check rejected: '+ '; '.join(errors))

def deal_request(mt5,symbol,info,side,volume,tick,max_slippage,comment,sl=None,tp=None,position=None):
    req=dict(action=mt5.TRADE_ACTION_DEAL,symbol=symbol,volume=float(volume),
        type=entry_kind(mt5,side),magic=MAGIC,comment=comment,
        deviation=max(1,int(math.floor(max_slippage/float(info.point)))))
    # Market execution ignores request price; other execution modes need it.
    if int(info.trade_exemode)!=getattr(mt5,'SYMBOL_TRADE_EXECUTION_MARKET',2):
        req['price']=float(tick.ask if side==1 else tick.bid)
    if sl is not None:req['sl']=float(sl)
    if tp is not None:req['tp']=float(tp)
    if position is not None:req['position']=int(position)
    return req

def positions(mt5,symbol):
    p=mt5.positions_get(symbol=symbol)
    if p is None:raise NotReady('positions_get: '+str(mt5.last_error()))
    return list(p)

def pending_orders(mt5,symbol):
    p=mt5.orders_get(symbol=symbol)
    if p is None:raise NotReady('orders_get: '+str(mt5.last_error()))
    return list(p)

def side_of(mt5,p):return 1 if int(p.type)==mt5.POSITION_TYPE_BUY else -1
