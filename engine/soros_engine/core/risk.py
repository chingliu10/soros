"""Risk estimates and broker-volume/price validation."""
import math
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from .common import SafetyStop
COST_BUFFER=.20
def valid(x):return math.isfinite(float(x))
def dec(x):return Decimal(str(x))
def rounded(x,step,up=False):
    return float((dec(x)/dec(step)).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)*dec(step))
def same_price(a,b,step):
    return valid(a) and valid(b) and abs(float(a)-float(b))<=step*.25+1e-10

def protect_prices(side,entry,raw_stop,step,digits,reward_risk=2):
    """Round structural stop OUTWARD, and round 2R target outward to broker tick."""
    stop=round(rounded(raw_stop,step,up=side==-1),digits)
    risk=side*(dec(entry)-dec(stop))
    if risk<=0 or not valid(risk):raise SafetyStop('Invalid structural stop')
    target=round(rounded(dec(entry)+side*dec(reward_risk)*risk,step,up=side==1),digits)
    if side*(target-entry)<=0:raise SafetyStop('Invalid target')
    return stop,target

def valid_protection(side,stop,target,tick,info,modify=False):
    distance=float(info.trade_stops_level)*float(info.point)
    if modify:distance=max(distance,float(info.trade_freeze_level)*float(info.point))
    q=float(tick.bid if side==1 else tick.ask)
    return side*(q-stop)>0 and side*(target-q)>0 and side*(q-stop)+1e-9>=distance and side*(target-q)+1e-9>=distance

def entry_kind(mt5,side):return mt5.ORDER_TYPE_BUY if side==1 else mt5.ORDER_TYPE_SELL

def calc_risk(mt5,symbol,side,vol,entry,stop,extra=COST_BUFFER):
    # MT5 reports estimated P/L in the account's own currency.
    x=mt5.order_calc_profit(entry_kind(mt5,side),symbol,float(vol),float(entry),float(stop-side*extra))
    if x is None or not valid(x) or x>=0:raise SafetyStop('Could not estimate stop risk using order_calc_profit')
    return -float(x)

def size_volume(mt5,symbol,info,side,entry,stop,risk_money,max_lots,max_slippage):
    # Include an adverse entry buffer, and a .20 quote-unit exit/cost buffer.
    base=float(info.volume_min);step=float(info.volume_step)
    if base<=0 or step<=0:raise SafetyStop('Invalid broker volume constraints')
    estimated=calc_risk(mt5,symbol,side,base,entry+side*max_slippage,stop)
    cap=min(float(info.volume_max),float(max_lots),base*risk_money/estimated)
    limit=float(getattr(info,'volume_limit',0) or 0)
    if limit>0:cap=min(cap,limit)
    if cap+1e-12<base:return 0.,estimated
    vol=rounded(cap,step)
    if vol+1e-12<base:return 0.,estimated
    loss=calc_risk(mt5,symbol,side,vol,entry+side*max_slippage,stop)
    # Never round up to broker minimum or exceed the user-specified cap.
    if loss>risk_money+1e-8:
        vol=rounded(max(0.,vol-step),step)
        if vol+1e-12<base:return 0.,estimated
        loss=calc_risk(mt5,symbol,side,vol,entry+side*max_slippage,stop)
    if loss>risk_money+1e-8 or vol>cap+1e-10:raise SafetyStop('Risk/volume cap check failed')
    return vol,loss
