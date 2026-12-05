#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""永续 prop（Propr / My Funded Perps / E8）vs FTMO 2-Step：同一条 QQQ 日内路径的买号回报测算。

每个起点 = 买一张号，看满 365 天：考核 → funded（通过后 DELAY 个交易日开始）→ 反复出金直到爆仓或到期。
爆仓 = 碰到官方日亏 / 总亏地板（EA 在剩余额度 95% 处停手，滑点穿过去仍算爆）。
永续手续费按名义本金比例加在每股滑点上（每边），FTMO CFD 点差沿用历史回测的 $0.01/股。
XYZ100 / NAS100 永续与 QQQ 的价差、周末、资金费都只粗略计入手续费里。

用法：python3 research/perps_prop_vs_ftmo.py
"""

from __future__ import annotations

import os as _os
import sys as _sys
ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, ROOT)
_sys.path.insert(0, _os.path.join(ROOT, 'research'))
_os.chdir(ROOT)

import multiprocessing as mp
from datetime import timedelta
from math import floor

import numpy as np
import pandas as pd

import ftmo_ibkr_combo_backtest as combo
import prop_payout_study as pps
from backtest import simulate_day

HORIZON = 365
STEP = 5
DELAY = 3
STOP_BUFFER = 0.95
LEVS = (0.5, 0.75, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0)

# fee_pct：每边成本（手续费 + 日内持仓资金费 / swap 折算）
PLANS = {
    'FTMO 2-Step 200K': dict(
        size=200_000, price=1_250, refund=True, fee_pct=0.0,
        phases=((0.10, 4), (0.05, 4)), tp_buffer=0.01, touch_pass=False,
        daily=0.05, daily_base='init', static=0.10, trail=None, day_cap=0.0,
        payout='ftmo', split=0.80),
    'Propr Classic 1-Step 200K': dict(
        size=200_000, price=1_998, refund=False, fee_pct=0.0001,
        phases=((0.10, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.03, daily_base='day', static=0.06, trail=None, day_cap=0.0,
        payout='sweep', min_pay=100, split=0.80),
    'Propr Pro 1-Step 200K': dict(
        size=200_000, price=1_399, refund=False, fee_pct=0.0001,
        phases=((0.12, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.03, daily_base='day', static=0.05, trail=None, day_cap=0.0,
        payout='sweep', min_pay=100, split=0.80),
    'Propr Turbo 1-Step 200K': dict(
        size=200_000, price=899, refund=False, fee_pct=0.0001,
        phases=((0.09, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.03, daily_base='day', static=0.03, trail=None, day_cap=0.0,
        payout='sweep', min_pay=100, split=0.80),
    'Propr 2-Step 200K': dict(
        size=200_000, price=1_499, refund=False, fee_pct=0.0001,
        phases=((0.05, 0), (0.10, 0)), tp_buffer=0.0, touch_pass=True,
        daily=0.05, daily_base='day', static=None, trail=0.08, day_cap=0.0,
        payout='sweep', min_pay=100, split=0.80),
    'Propr 1-Step Max 50K': dict(
        size=50_000, price=495, refund=False, fee_pct=0.00002,
        phases=((0.10, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.03, daily_base='day', static=0.05, trail=None, day_cap=0.0,
        payout='sweep', min_pay=100, split=0.80),
    'MFP Elite 50K': dict(
        size=50_000, price=495, refund=False, fee_pct=0.00003,
        phases=((0.10, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.03, daily_base='init', static=0.05, trail=None, day_cap=0.0,
        payout='sweep', min_pay=500, split=0.80),
    'MFP Select 100K': dict(
        size=100_000, price=360, refund=False, fee_pct=0.00003,
        phases=((0.09, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.03, daily_base='init', static=0.03, trail=None, day_cap=0.0,
        payout='mfp_select', min_pay=100, buffer=0.02, split=0.80),
    'E8 Pro 200K (8%)': dict(
        size=200_000, price=499, refund=False, fee_pct=0.00006,
        phases=((0.08, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.025, daily_base='init', static=0.08, trail=None, day_cap=0.02,
        payout='e8pro', split=0.80),
    'E8 Classic 50K': dict(
        size=50_000, price=449, refund=False, fee_pct=0.00006,
        phases=((0.08, 0),), tp_buffer=0.0, touch_pass=True,
        daily=0.02, daily_base='init', static=0.04, trail=None, day_cap=0.0,
        payout='sweep', min_pay=125, split=0.80),
}

# 每人可同时持有的 funded 上限（官方规则；自动化可行性见报告）
MAX_FUNDED = {
    'FTMO 2-Step 200K': 400_000,
    'Propr Classic 1-Step 200K': 300_000, 'Propr Pro 1-Step 200K': 300_000,
    'Propr Turbo 1-Step 200K': 300_000, 'Propr 2-Step 200K': 300_000, 'Propr 1-Step Max 50K': 300_000,
    'MFP Elite 50K': 100_000, 'MFP Select 100K': 100_000,
    'E8 Pro 200K (8%)': 500_000, 'E8 Classic 50K': 100_000,
}


def _day_paths_pct(args):
    """同 pps._day_paths，但额外成本按当日开盘价的比例折成每股滑点。"""
    i, pct = args
    d, g, pc = pps.DAYS[i]
    day_open = float(g['day_open'].iloc[0])
    pos = int(floor(pps.PATH_CAPITAL / day_open))
    cfg = dict(pps.BASE_CFG)
    cfg.update(initial_capital=pps.PATH_CAPITAL, slippage_per_share=0.01 + pct * day_open,
               enable_intraday_stop_loss=False, max_daily_loss_amount=0, max_daily_profit_amount=0,
               enable_per_trade_stop_loss=False)
    trades = combo.unpack_simulate_day(simulate_day(g, pc, pps.ALLOWED, pos, cfg, pps.PATH_CAPITAL))[0]
    notional = pos * day_open
    times = g['DateTime'].values
    lo_px, hi_px = g['Low'].values, g['High'].values
    out = []
    for t in trades:
        a = int(np.searchsorted(times, np.datetime64(pd.Timestamp(t['entry_time']))))
        b = int(np.searchsorted(times, np.datetime64(pd.Timestamp(t['exit_time']))))
        sh, ep, fee = t['position_size'], t['entry_price'], t.get('transaction_fees', 0.0) or 0.0
        if t['side'] == 'Long':
            adverse, favor = (lo_px[a + 1:b] - ep) * sh, (hi_px[a + 1:b] - ep) * sh
        else:
            adverse, favor = (ep - hi_px[a + 1:b]) * sh, (ep - lo_px[a + 1:b]) * sh
        f = t['pnl'] / notional
        lo = np.minimum.accumulate(np.append((adverse - fee) / notional, f))
        hi = np.maximum.accumulate(np.append((favor - fee) / notional, f))
        out.append((-lo, hi, f))
    return out


class Acct:
    def __init__(self, p, eng):
        self.p, self.eng, self.size = p, eng, float(p['size'])

    def day(self, j, cap, floor_):
        p, size = self.p, self.size
        limit = p['daily'] * (cap if p['daily_base'] == 'day' else size)
        self.eng.daily_stop = min(limit, max(cap - floor_, 1.0)) * STOP_BUFFER
        self.eng.day_cap = size * p['day_cap'] if p['day_cap'] else 0.0
        pnl, low, high, _ = self.eng.day(j, cap)
        bust = (cap - low >= limit) or (low <= floor_)
        if p['day_cap']:
            pnl = min(pnl, size * p['day_cap'])
            high = min(high, cap + size * p['day_cap'])
        return pnl, low, high, bust

    def floor_of(self, hwm):
        p, size = self.p, self.size
        if p['trail']:
            return min(hwm - size * p['trail'], size)
        return size * (1 - p['static'])

    def evaluate(self, j0, end):
        p, size = self.p, self.size
        j = j0
        for target, min_days in p['phases']:
            cap = hwm = size
            goal = size * (1 + target)
            tp = goal + size * p['tp_buffer']
            start = j
            done = False
            while j <= end:
                pnl, low, high, bust = self.day(j, cap, self.floor_of(hwm))
                if bust:
                    return 'fail', j
                if high >= tp:
                    pnl = min(pnl, tp - cap)
                cap += pnl
                hwm = max(hwm, cap)
                if cap >= goal and (j - start + 1) >= min_days:
                    done = True
                    break
                j += 1
            if not done:
                return 'open', end
            j += 1
        return 'pass', j - 1

    def funded(self, k, end, dates):
        p, size = self.p, self.size
        cap = hwm = base = size
        paid_any = False
        cash, first_amt, first_j, n_pay = 0.0, 0.0, None, 0
        cycle = dates[k]
        for j in range(k, end + 1):
            if p['payout'] == 'mfp_select' and paid_any:
                floor_ = size
            elif p['payout'] == 'e8pro' and paid_any:
                floor_ = size
            else:
                floor_ = self.floor_of(hwm)
            pnl, low, high, bust = self.day(j, cap, floor_)
            if bust:
                return 'bust', cash, first_amt, first_j, n_pay, j
            cap += pnl
            hwm = max(hwm, cap)
            amt = 0.0
            kind = p['payout']
            if kind == 'ftmo':
                if (dates[j] - cycle).days >= 14 and cap - size > 20:
                    amt, cap, cycle = (cap - size) * p['split'], size, dates[j]
            elif kind == 'sweep':
                if cap - size >= p['min_pay']:
                    amt, cap, hwm = (cap - size) * p['split'], size, size
            elif kind == 'mfp_select':
                keep = size * (1 + p['buffer'])
                if cap - keep >= p['min_pay']:
                    amt, cap = (cap - keep) * p['split'], keep
            elif kind == 'e8pro':
                if cap - size >= 0.01 * size and cap - base >= 0.01 * size:
                    req = 0.5 * (cap - size)
                    amt, cap = req * p['split'], cap - req
                    base = cap
            if amt > 0:
                if not paid_any:
                    first_amt, first_j = amt, j
                paid_any = True
                cash += amt
                n_pay += 1
        return 'alive', cash, first_amt, first_j, n_pay, end


def run_one(spec):
    name, lev = spec
    p = PLANS[name]
    dates = [d for d, _, _ in pps.DAYS]
    eng = pps.Engine(lev, float(p['size']), p['fee_pct'], daily_stop=1.0)
    acct = Acct(p, eng)
    rows = []
    for i, end in DEADLINES:
        st, e = acct.evaluate(i, end)
        res = dict(passed=st == 'pass', bust=st == 'fail', cash=0.0, first=0.0, t_fund=None, t_pay=None, n_pay=0,
                   bust_pre=st == 'fail')
        if st == 'pass':
            res['t_fund'] = (dates[e] - dates[i]).days
            k = e + 1 + DELAY
            if k <= end:
                fst, cash, first, fj, n_pay, fe = acct.funded(k, end, dates)
                res.update(cash=cash, first=first, n_pay=n_pay, bust=fst == 'bust')
                res['bust_pre'] = fst == 'bust' and fj is None
                if fj is not None:
                    res['t_pay'] = (dates[fj] - dates[i]).days
        rows.append(res)
    return spec, rows


def summarize(name, rows):
    p = PLANS[name]
    n = len(rows)
    paid = [r for r in rows if r['first'] > 0]
    refund = p['price'] if p['refund'] else 0.0
    net = [r['cash'] + (refund if r['first'] > 0 else 0.0) - p['price'] for r in rows]
    med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None
    return {
        'bust_pre': sum(r['bust_pre'] for r in rows) / n,
        'bust': sum(r['bust'] for r in rows) / n,
        'funded': sum(r['passed'] for r in rows) / n,
        'pay': len(paid) / n,
        'first_med': med([r['first'] for r in paid]) or 0.0,
        'cash_mean': sum(r['cash'] for r in rows) / n,
        'net_mean': sum(net) / n,
        'roi': sum(net) / n / p['price'],
        't_fund': med([r['t_fund'] for r in rows if r['t_fund'] is not None]),
        't_pay': med([r['t_pay'] for r in rows if r['t_pay'] is not None]),
        'npay': sum(r['n_pay'] for r in rows) / n,
    }


DEADLINES = []


def main():
    global DEADLINES
    pps.load()
    dates = [d for d, _, _ in pps.DAYS]
    print(f'交易日 {len(dates)}：{dates[0]} ~ {dates[-1]}', flush=True)
    pcts = sorted({p['fee_pct'] for p in PLANS.values()})
    with mp.get_context('fork').Pool(6) as pool:
        for pct in pcts:
            pps.PATHS[pct] = pool.map(_day_paths_pct, [(i, pct) for i in range(len(pps.DAYS))], chunksize=20)
            print(f'  路径 fee {pct:.5%}/边 完成', flush=True)
    last = dates[-1]
    for i in range(0, len(dates), STEP):
        end_day = dates[i] + timedelta(days=HORIZON)
        if end_day > last:
            break
        end = i
        while end + 1 < len(dates) and dates[end + 1] <= end_day:
            end += 1
        DEADLINES.append((i, end))
    print(f'起点 {len(DEADLINES)} 个（每 {STEP} 个交易日一个，每个看满 {HORIZON} 天）', flush=True)
    specs = [(name, lev) for name in PLANS for lev in LEVS]
    res = {}
    with mp.get_context('fork').Pool(6) as pool:
        for spec, rows in pool.imap_unordered(run_one, specs):
            res[spec] = summarize(spec[0], rows)
    for name in PLANS:
        p = PLANS[name]
        print(f'\n== {name}  价格 ${p["price"]:,}  每边成本 {p["fee_pct"]:.4%}  funded 上限 ${MAX_FUNDED[name]:,}')
        for lev in LEVS:
            s = res[(name, lev)]
            print(f'  {lev:>4g}x  首次出金前爆 {s["bust_pre"]:5.1%}  一年内爆 {s["bust"]:5.1%}  funded {s["funded"]:5.1%}  '
                  f'出金 {s["pay"]:5.1%}  首笔中位 ${s["first_med"]:>7,.0f}  一年到手均值 ${s["cash_mean"]:>7,.0f}  '
                  f'净赚均值 ${s["net_mean"]:>7,.0f}  ROI {s["roi"]:+6.0%}  出金笔数 {s["npay"]:4.1f}  '
                  f'通过中位 {s["t_fund"]} 天  首出中位 {s["t_pay"]} 天', flush=True)
    print('\n== 每个方案净赚最高的杠杆')
    for name in PLANS:
        lev, s = max(((lev, res[(name, lev)]) for lev in LEVS), key=lambda x: x[1]['net_mean'])
        slots = MAX_FUNDED[name] / PLANS[name]['size']
        print(f'  {name:28} {lev:g}x  首出前爆 {s["bust_pre"]:.0%}  出金 {s["pay"]:.0%}  一年净赚 ${s["net_mean"]:,.0f}/号  '
              f'ROI {s["roi"]:+.0%}  上限 {slots:g} 张 → ${s["net_mean"] * slots:,.0f}/年')


if __name__ == '__main__':
    main()
