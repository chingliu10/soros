"""Only reviewed, locally installed strategy modules may be selected."""
from .sniper import v1
from .lowkey import v1 as lowkey_v1
from .moses import v1 as moses_v1
from . import execution_probe
STRATEGIES={execution_probe.STRATEGY_ID:execution_probe,v1.STRATEGY_ID:v1,lowkey_v1.STRATEGY_ID:lowkey_v1,moses_v1.STRATEGY_ID:moses_v1}
def load_strategy(strategy_id):
    try:return STRATEGIES[strategy_id]
    except KeyError:raise ValueError("Unknown or uninstalled strategy") from None
