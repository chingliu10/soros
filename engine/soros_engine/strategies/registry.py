"""Only reviewed, locally installed strategy modules may be selected."""
from .sniper import v1
STRATEGIES={v1.STRATEGY_ID:v1}
def load_strategy(strategy_id):
    try:return STRATEGIES[strategy_id]
    except KeyError:raise ValueError("Unknown or uninstalled strategy") from None
