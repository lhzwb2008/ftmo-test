#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""半交易日的下一交易日是否可以放开交易（Aqua Pay Later 200K Funded 口径）。

现状：半日及其下一交易日都不交易。下一交易日不交易，是因为 lookback=1 时 sigma 取上一交易日
每个分钟点的波动，半日午后没有数据。
放开方案：半日本身仍不交易；下一交易日照常交易，sigma 跳过半日，改用再前一个完整交易日
（backtest.py 的 trade_after_half_day=True）。

两种方案其余完全相同，逐日比较放开后多出来的那些交易日的盈亏。
  aqua：2x，单笔硬止损 0.95% 初始资金，日亏 3%（EA 提前 5% 缓冲），日盈帽 $1100
  raw ：1x，不设日亏 / 日盈帽 / 硬止损，看信号本身
数据：Quantra 2014-09 起的 QQQ 分钟数据；另用实盘同源的 qqq_longport.csv（2024 起）复核。

用法：python3 research/half_day_next_study.py
"""

from __future__ import annotations

import os as _os
import sys as _sys
ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, ROOT)
_os.chdir(ROOT)  # 数据与输出路径均相对仓库根目录

import contextlib
import io
import multiprocessing as mp
import os
from datetime import date

import pandas as pd

import backtest
from strategy_params import (
    K1, K2, LOOKBACK_DAYS, TRAILING_TP_ACTIVATION_PCT, TRAILING_TP_CALLBACK_PCT,
    ENTRY_TREND_ER5_MIN, ENTRY_TREND_RANGE1_MAX, ENTRY_TREND_SIGMA_MIN,
    QUIET_OPEN_REL_THRESHOLD, QUIET_OPEN_LOOKBACK_DAYS, QUIET_OPEN_POSITION_MULT,
)

LONG_DATA = '/Users/wenbozhang/workspace/Quantra/experiments/regime_delever_study/data/qqq_2014_now.csv'
LIVE_DATA = 'qqq_longport.csv'
INITIAL = 200_000.0


def make_config(data_path, start, end, scenario, trade_after_half_day):
    cfg = {
        'data_path': data_path,
        'ticker': 'QQQ',
        'initial_capital': INITIAL,
        'lookback_days': LOOKBACK_DAYS,
        'start_date': start,
        'end_date': end,
        'check_interval_minutes': 15,
        'enable_transaction_fees': True,
        'transaction_fee_per_share': 0.008166,
        'min_round_trip_fee': 2.16,
        'slippage_per_share': 0.01,
        'trading_start_time': (9, 40),
        'trading_end_time': (15, 40),
        'max_positions_per_day': 10,
        'print_daily_trades': False,
        'print_trade_details': False,
        'show_equity_report': False,
        'K1': K1,
        'K2': K2,
        'enable_k_side_adjustment': False,
        'use_vwap': False,
        'quiet_open_half_position': True,
        'quiet_open_rel_threshold': QUIET_OPEN_REL_THRESHOLD,
        'quiet_open_lookback_days': QUIET_OPEN_LOOKBACK_DAYS,
        'quiet_open_position_mult': QUIET_OPEN_POSITION_MULT,
        'enable_trailing_take_profit': True,
        'trailing_tp_activation_pct': TRAILING_TP_ACTIVATION_PCT,
        'trailing_tp_callback_pct': TRAILING_TP_CALLBACK_PCT,
        'stop_entries_after_trailing_tp': False,
        'entry_trend_filter': [
            {'metric': 'er5', 'min': ENTRY_TREND_ER5_MIN},
            {'metric': 'range1', 'max': ENTRY_TREND_RANGE1_MAX},
            {'metric': 'sigma', 'min': ENTRY_TREND_SIGMA_MIN},
        ],
        'trade_after_half_day': trade_after_half_day,
    }
    if scenario == 'aqua':
        cfg.update({
            'leverage': 2.0,
            'enable_intraday_stop_loss': True,
            'max_daily_loss_amount': INITIAL * 0.03 * (1 - 0.05),
            'intraday_stop_loss_mode': 'from_day_start',
            'hard_sl_pct_of_initial': 0.0095,
            'max_daily_profit_amount': 1100.0,
        })
    else:
        cfg.update({
            'leverage': 1.0,
            'enable_intraday_stop_loss': False,
            'enable_per_trade_stop_loss': False,
            'max_daily_profit_amount': 0.0,
        })
    return cfg


def run(cfg):
    with contextlib.redirect_stdout(io.StringIO()):
        daily, _, trades, metrics = backtest.run_backtest(cfg)
    daily = daily.reset_index() if 'Date' not in daily.columns else daily.copy()
    daily['Date'] = pd.to_datetime(daily['Date']).dt.date
    daily['pnl_usd'] = daily['capital'].diff().fillna(daily['capital'].iloc[0] - INITIAL)
    keep = {k: metrics.get(k) for k in ('total_return', 'mdd')}
    return daily[['Date', 'daily_return', 'pnl_usd', 'capital']], trades[['Date']] if len(trades) else trades, keep


def run_job(job):
    data_path, start, end, scenario, flag = job
    return job, run(make_config(data_path, start, end, scenario, flag))


def next_days_after_half(data_path, start, end):
    df = pd.read_csv(data_path, parse_dates=['DateTime'])
    df['Date'] = df['DateTime'].dt.date
    df['Time'] = df['DateTime'].dt.strftime('%H:%M')
    half = backtest.find_half_days(df)
    dates = sorted(df['Date'].unique())
    pairs = [(dates[i], dates[i + 1]) for i in range(len(dates) - 1) if dates[i] in half]
    return [(h, n) for h, n in pairs if start <= n <= end]


def study(label, data_path, start, end, scenario, results):
    pairs = next_days_after_half(data_path, start, end)
    base_daily, _, base_m = results[(data_path, start, end, scenario, False)]
    new_daily, new_trades, new_m = results[(data_path, start, end, scenario, True)]

    new_by_date = new_daily.set_index('Date')
    base_by_date = base_daily.set_index('Date')
    trade_dates = pd.to_datetime(new_trades['Date']).dt.date if len(new_trades) else pd.Series([], dtype=object)

    rows = []
    for half_day, next_day in pairs:
        if next_day not in new_by_date.index:
            continue
        r = float(new_by_date.loc[next_day, 'daily_return'])
        base_r = float(base_by_date.loc[next_day, 'daily_return']) if next_day in base_by_date.index else 0.0
        rows.append({
            'half_day': half_day,
            'next_day': next_day,
            'weekday': next_day.strftime('%a'),
            'trades': int((trade_dates == next_day).sum()),
            'ret_pct': r * 100,
            'pnl_usd': float(new_by_date.loc[next_day, 'pnl_usd']),
            'equity': float(new_by_date.loc[next_day, 'capital']),
            'base_ret_pct': base_r * 100,
        })
    out = pd.DataFrame(rows)

    print('\n' + '=' * 78)
    print(f'{label} | {scenario} | {start} ~ {end}')
    print('=' * 78)
    if out.empty:
        print('区间内没有半日后的交易日')
        return out
    print(out.to_string(index=False, float_format=lambda v: f'{v:,.2f}'))
    traded = out[out['trades'] > 0]
    wins = (out['ret_pct'] > 0).sum()
    losses = (out['ret_pct'] < 0).sum()
    print(f'\n半日后一天 {len(out)} 个，有成交 {len(traded)} 个，盈 {wins} / 亏 {losses}')
    print(f'合计 {out["ret_pct"].sum():+.2f}%（实际 ${out["pnl_usd"].sum():+,.0f}），'
          f'平均每天 {out["ret_pct"].mean():+.3f}%，有成交日平均 {traded["ret_pct"].mean() if len(traded) else 0:+.3f}%')
    print(f'最差一天 {out["ret_pct"].min():+.2f}%（{out.loc[out["ret_pct"].idxmin(), "next_day"]}），'
          f'最好一天 {out["ret_pct"].max():+.2f}%')
    all_days = new_daily[new_daily['daily_return'] != 0]['daily_return'] * 100
    print(f'对照：同方案所有有成交日平均 {all_days.mean():+.3f}%，中位数 {all_days.median():+.3f}%')
    print(f'总收益 现状 {(base_m["total_return"] or 0) * 100:+.1f}% → 放开 {(new_m["total_return"] or 0) * 100:+.1f}%；'
          f'最大回撤 现状 {(base_m["mdd"] or 0) * 100:.1f}% → 放开 {(new_m["mdd"] or 0) * 100:.1f}%')
    both = base_by_date[['daily_return']].join(new_by_date[['daily_return']], lsuffix='_base', rsuffix='_new', how='inner')
    others = both[~both.index.isin(out['next_day'])]
    diff = others['daily_return_new'] - others['daily_return_base']
    print(f'其它交易日收益变化超过 0.01% 的天数 {(diff.abs() > 1e-4).sum()}，最大变化 {diff.abs().max() * 100:.3f}%')
    usd_diff = others.index.map(lambda d: new_by_date.loc[d, 'pnl_usd'] - base_by_date.loc[d, 'pnl_usd'])
    print(f'期末权益 现状 ${base_daily["capital"].iloc[-1]:,.0f} → 放开 ${new_daily["capital"].iloc[-1]:,.0f}'
          f'（半日后一天贡献 ${out["pnl_usd"].sum():+,.0f}，其它日因权益路径不同变化 ${sum(usd_diff):+,.0f}）')
    return out


def main():
    if not os.path.exists(LONG_DATA):
        raise SystemExit(f'缺少 {LONG_DATA}')
    long_start, long_end = date(2014, 10, 15), date(2026, 11, 20)
    live_start, live_end = date(2024, 2, 15), date(2026, 11, 20)
    if len(_sys.argv) > 1 and _sys.argv[1] == '2020':
        # 2020 起 200K 重新起算，权益不会像 12 年回测那样偏离 200K 太远
        start_2020 = date(2020, 1, 2)
        studies = [
            ('Quantra 2020+', LONG_DATA, start_2020, long_end, 'aqua'),
            ('Quantra 2020+', LONG_DATA, start_2020, long_end, 'raw'),
        ]
    else:
        studies = [
            ('Quantra 2014+', LONG_DATA, long_start, long_end, 'aqua'),
            ('Quantra 2014+', LONG_DATA, long_start, long_end, 'raw'),
            ('qqq_longport（实盘同源）', LIVE_DATA, live_start, live_end, 'aqua'),
        ]
    jobs = [(p, s, e, sc, flag) for _, p, s, e, sc in studies for flag in (False, True)]
    with mp.Pool(len(jobs)) as pool:
        results = dict(pool.map(run_job, jobs))
    for label, p, s, e, sc in studies:
        study(label, p, s, e, sc, results)


if __name__ == '__main__':
    main()
