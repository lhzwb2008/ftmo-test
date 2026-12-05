#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最近两年：E8 Pro vs E8 Classic（截图那档，日亏 2%、总亏 4%），当前策略的出金总额。

Pro：目标 8%，日亏 2.5%，总亏 8%，每天只算 2%；funded 利润满 1% 提走已计入利润的 50%×80%，
第一次出金后地板抬到本金。
Classic：目标 8%，不封顶，可以一天过；日亏 2%，总亏 4% 且出金后不动；净利润按 80% 提，
满 $125 就提（到手至少 $100）。考核利润不带进 funded。EA 在亏损额度的 95% 停手。
"""

from __future__ import annotations

import os as _os
import sys as _sys
ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, ROOT)
_os.chdir(ROOT)

from datetime import date, timedelta

import prop_payout_study as pps

pps.MERGED = 'qqq_longport.csv'
pps.DATA_START = date(2023, 12, 1)
pps.SIM_START = date(2024, 1, 1)

DELAY = 3
STOP_BUFFER = 0.95
LEVS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0)
RULES = {
    'pro': dict(daily=0.025, cap=0.02, max_loss=0.08),
    'classic': dict(daily=0.02, cap=0.0, max_loss=0.04),
}


def one_day(eng, rule, size, j, cap, floor):
    limit = size * rule['daily']
    eng.daily_stop = min(limit, max(cap - floor, 1.0)) * STOP_BUFFER
    eng.day_cap = size * rule['cap'] if rule['cap'] else 0.0
    pnl, low, high, _ = eng.day(j, cap)
    bust = (cap - low >= limit) or (low <= floor)
    if rule['cap']:
        room = size * rule['cap']
        pnl = min(pnl, room)
        high = min(high, cap + room)
    return pnl, high, bust


def phase(eng, rule, size, j0, end):
    cap = size
    floor = size * (1 - rule['max_loss'])
    goal = size * 1.08
    for j in range(j0, end + 1):
        pnl, high, bust = one_day(eng, rule, size, j, cap, floor)
        if bust:
            return 'fail', j
        if high >= goal:
            pnl = min(pnl, goal - cap)
        cap += pnl
        if cap >= goal:
            return 'pass', j
    return 'open', end


def funded(eng, kind, rule, size, k, end):
    cap = base = size
    floor = size * (1 - rule['max_loss'])
    cash = 0.0
    n = 0
    for j in range(k, end + 1):
        pnl, high, bust = one_day(eng, rule, size, j, cap, floor)
        if bust:
            return cash, n, True
        cap += pnl
        if kind == 'pro':
            profit = cap - size
            if profit >= 0.01 * size and cap - base >= 0.01 * size:
                amt = 0.5 * profit
                cash += amt * 0.80
                n += 1
                cap -= amt
                base = cap
                floor = size
        elif cap - size >= 125:
            cash += (cap - size) * 0.80
            n += 1
            cap = size
    return cash, n, False


def run_one(kind, lev, size, i, end, dates):
    eng = pps.Engine(lev, size, 0.0, daily_stop=1.0)
    rule = RULES[kind]
    st, e = phase(eng, rule, size, i, end)
    if st != 'pass':
        return st == 'fail', False, 0.0, 0
    k = e + 1 + DELAY
    if k > end:
        return False, True, 0.0, 0
    cash, n, bust = funded(eng, kind, rule, size, k, end)
    return bust, True, cash, n


def summarize(rows):
    n = len(rows)
    bust = sum(r[0] for r in rows) / n
    funded = sum(r[1] for r in rows) / n
    cash = [r[2] for r in rows]
    paid = sum(c > 0 for c in cash) / n
    return {
        'n': n, 'bust': bust, 'funded': funded, 'paid': paid,
        'mean': sum(cash) / n,
        'med': sorted(cash)[n // 2],
        'pays': sum(r[3] for r in rows) / n,
    }


def main():
    pps.load()
    last = pps.DAYS[-1][0]
    start = last - timedelta(days=730)
    pps.DAYS = [row for row in pps.DAYS if row[0] >= start]
    dates = [d for d, _, _ in pps.DAYS]
    print(f'{dates[0]} ~ {dates[-1]}，{len(dates)} 个交易日', flush=True)
    pps.build_paths((0.0,))
    year_end = []
    for i, d in enumerate(dates):
        limit = d + timedelta(days=365)
        if limit > last:
            break
        end = i
        while end + 1 < len(dates) and dates[end + 1] <= limit:
            end += 1
        year_end.append((i, end))
    full_end = len(dates) - 1
    print(f'一年期起点 {len(year_end)} 个；整段一只号从 {dates[0]} 拿到 {dates[-1]}\n', flush=True)

    year, full = {}, {}
    for kind in ('pro', 'classic'):
        for size in (50_000.0, 5_000.0):
            for lev in LEVS:
                rows = [run_one(kind, lev, size, i, end, dates) for i, end in year_end]
                year[(kind, size, lev)] = summarize(rows)
                full[(kind, size, lev)] = run_one(kind, lev, size, 0, full_end, dates)
                s = year[(kind, size, lev)]
                f = full[(kind, size, lev)]
                print(f'{kind:7} ${size/1000:.0f}K {lev:g}x  '
                      f'一年均值 爆仓 {s["bust"]:.0%} funded {s["funded"]:.0%} 有出金 {s["paid"]:.0%} '
                      f'出金 ${s["mean"]:,.0f}（中位 ${s["med"]:,.0f}，{s["pays"]:.1f} 笔）  '
                      f'| 整段两年 ${f[2]:,.0f} 爆仓={f[0]} funded={f[1]} {f[3]} 笔',
                      flush=True)

    print('\n同一 5 万、一年出金均值，按爆仓率配平')
    for lev in LEVS:
        cs = year[('classic', 50_000.0, lev)]
        pk, ps = min(((lv, year[('pro', 50_000.0, lv)]) for lv in LEVS),
                     key=lambda x: abs(x[1]['bust'] - cs['bust']))
        print(f'Classic {lev:g}x 爆仓 {cs["bust"]:.0%} 出金 ${cs["mean"]:,.0f}  ↔  '
              f'Pro {pk:g}x 爆仓 {ps["bust"]:.0%} 出金 ${ps["mean"]:,.0f}')


if __name__ == '__main__':
    main()
