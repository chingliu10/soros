# SOROS Lowkey Pyramid V1 — research

This directory preserves the historical research and frozen holdout implementation. These scripts are **not a live strategy worker**, do not submit orders, and are not connected to the SOROS Sniper engine. The MT5 exporter only reads candle history from an already-connected terminal.

## Files

- `mt5_lowkey_historical_research.py`: initial mechanical zone/sweep/shift OHLC research and candidate export.
- `lowkey_pyramid_v1.py`: historical comparison of single entries, one-add and two-add campaigns, and exit policies.
- `lowkey_pyramid_holdout.py`: frozen C2_FRESH / B_ONE_ADD / BASKET_BE_2R holdout on Deriv XAUUSD; 8-hour cap, 0.05R cost per deployed risk, with sensitivity checks.
- `mt5_lowkey_holdout_export.py`: Deriv MT5 read-only holdout history exporter and coverage audit.

## Reproduce locally

Run from this directory with Python 3 and NumPy/pandas. The historical candle ZIP files and generated research outputs are not included.

```sh
python -m pip install numpy pandas
python mt5_lowkey_historical_research.py --self-test
python -c "import lowkey_pyramid_v1 as p; p.selftest()"
python mt5_lowkey_holdout_export.py --self-test
python mt5_lowkey_historical_research.py --zip moses_deriv_candles.zip --out lowkey_backtest_results
python lowkey_pyramid_v1.py --zip moses_deriv_candles.zip --candidates lowkey_backtest_results/candidates.csv --out lowkey_pyramid_v1_results
python lowkey_pyramid_holdout.py --zip lowkey_holdout_deriv.zip --out lowkey_pyramid_holdout_results
```

The holdout exporter additionally requires a compatible Windows x64 Python installation, the MetaTrader5 package, and a connected Deriv terminal (`DerivBVI-Server`, `XAUUSD` by default).

```sh
python -m pip install MetaTrader5
python mt5_lowkey_holdout_export.py --out lowkey_holdout_deriv.zip
```

The holdout validation expects Deriv candle data and contract metadata, not Exness `XAUUSDm`. Do not substitute brokers without separately validating their data and execution specifications.

## Limitations

OHLC simulation approximates quotes and intrabar execution. It does not reproduce real tick paths, latency, slippage, minimum lot sizing, margin constraints, or live account execution. Missing history and gap handling introduce uncertainty. Historical holdout results are not prospective demo results or proof of live profitability. Live strategy integration and demo validation remain separate work.
