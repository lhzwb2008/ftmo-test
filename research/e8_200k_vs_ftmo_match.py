#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E8 Pro 200K（一步，8% / 日亏 2.5% / 总亏 8% / 日盈只算 2%）vs FTMO 2-Step 200K。

同一条 QQQ 日内路径、考核和 funded 用同一个杠杆。爆仓 = 购买日起 365 天内、
第一次出金之前碰到官方日亏或总亏（EA 在额度的 95% 停手，滑点穿过去仍算爆）。
出金之后的地板上移不计入这个爆仓率。

E8：一步目标 8%，无最少天数；funded 从初始资金重开；利润满 1% 当天提走已计入利润的
50% × 80%（到手 40%）。FTMO：10% + 5%，每步至少 4 个交易日，目标再加 1% 盘中止盈；
funded 满 14 天提走全部利润 × 80%。报名费退还不计进出金金额。
"""

from __future__ import annotations

import os as _os
import sys as _sys
ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, ROOT)
_os.chdir(ROOT)

from datetime import timedelta

import prop_payout_study as pps

if _os.path.exists('qqq_longport.csv'):
    pps.MERGED = 'qqq_longport.csv'
    from datetime import date
    pps.DATA_START = date(2023, 12, 1)
    pps.SIM_START = date(2024, 1, 1)

SIZE = 200_000.0
HORIZON = 365
DELAY = 3
STOP_BUFFER = 0.95
E8_LEVS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0)
FTMO_LEVS = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0)


def one_day(eng, daily, cap_frac, j, cap, floor):
    limit = SIZE * daily
    eng.daily_stop = min(limit, max(cap - floor, 1.0)) * STOP_BUFFER
    eng.day_cap = SIZE * cap_frac if cap_frac else 0.0
    pnl, low, high, _ = eng.day(j, cap)
    bust = (cap - low >= limit) or (low <= floor)
    if cap_frac:
        room = SIZE * cap_frac
        pnl = min(pnl, room)
        high = min(high, cap + room)
    return pnl, low, high, bust


def phase(eng, daily, cap_frac, max_loss, j0, deadline, target, min_days, tp_buffer):
    cap = SIZE
    floor = SIZE * (1 - max_loss)
    goal = SIZE * (1 + target)
    tp = goal + SIZE * tp_buffer
    for j in range(j0, deadline + 1):
        pnl, low, high, bust = one_day(eng, daily, cap_frac, j, cap, floor)
        if bust:
            return 'fail', j
        if high >= tp:
            pnl = min(pnl, tp - cap)
        cap += pnl
        if cap >= goal and (j - j0 + 1) >= min_days:
            return 'pass', j
    return 'open', deadline


def funded_until_pay(eng, kind, k, deadline, dates):
    cap = base = SIZE
    daily, cap_frac, max_loss = (0.025, 0.02, 0.08) if kind == 'e8' else (0.05, 0.0, 0.10)
    floor = SIZE * (1 - max_loss)
    for j in range(k, deadline + 1):
        pnl, low, high, bust = one_day(eng, daily, cap_frac, j, cap, floor)
        if bust:
            return 'bust', j, 0.0
        cap += pnl
        if kind == 'e8':
            profit = cap - SIZE
            if profit >= 0.01 * SIZE and cap - base >= 0.01 * SIZE:
                return 'paid', j, 0.5 * profit * 0.80
        elif (dates[j] - dates[k]).days >= 14 and cap - SIZE >= 20:
            return 'paid', j, (cap - SIZE) * 0.80
    return 'open', deadline, 0.0


def run_lev(kind, lev, dates, deadline_of):
    eng = pps.Engine(lev, SIZE, 0.0, daily_stop=1.0)
    rows = []
    n = len(dates)
    for i, end in deadline_of:
        if kind == 'e8':
            st, e = phase(eng, 0.025, 0.02, 0.08, i, end, 0.08, 1, 0.0)
            passed = st == 'pass'
        else:
            st, e = phase(eng, 0.05, 0.0, 0.10, i, end, 0.10, 4, 0.01)
            if st == 'pass':
                j2 = e + 1
                if j2 > end:
                    st = 'open'
                else:
                    st, e = phase(eng, 0.05, 0.0, 0.10, j2, end, 0.05, 4, 0.01)
            passed = st == 'pass'
        bust = st == 'fail'
        paid = 0.0
        pay_i = None
        if passed:
            k = e + 1 + DELAY
            if k <= end and k < n:
                fst, fe, amt = funded_until_pay(eng, kind, k, end, dates)
                if fst == 'bust':
                    bust = True
                elif fst == 'paid':
                    paid = amt
                    pay_i = fe
        rows.append((bust, passed, paid, pay_i, e if passed else None, i))
    return rows


def summarize(rows, dates):
    n = len(rows)
    bust = sum(r[0] for r in rows) / n
    funded = sum(r[1] for r in rows) / n
    pays = [r[2] for r in rows if r[2] > 0]
    pay_rate = len(pays) / n
    t_fund, t_pay = [], []
    for bust_f, passed, paid, pay_i, e, i in rows:
        if passed and e is not None:
            t_fund.append((dates[e] - dates[i]).days)
        if pay_i is not None:
            t_pay.append((dates[pay_i] - dates[i]).days)
    return {
        'n': n, 'bust': bust, 'funded': funded, 'pay': pay_rate,
        'mean_pay': sum(pays) / len(pays) if pays else 0.0,
        'med_pay': sorted(pays)[len(pays) // 2] if pays else 0.0,
        'expect': sum(r[2] for r in rows) / n,
        't_fund': sorted(t_fund)[len(t_fund) // 2] if t_fund else None,
        't_pay': sorted(t_pay)[len(t_pay) // 2] if t_pay else None,
    }


def main():
    pps.load()
    dates = [d for d, _, _ in pps.DAYS]
    print(f'交易日 {len(dates)}：{dates[0]} ~ {dates[-1]}，数据 {pps.MERGED}', flush=True)
    pps.build_paths((0.0,))
    last = dates[-1]
    deadline_of = []
    for i, d in enumerate(dates):
        end_day = d + timedelta(days=HORIZON)
        if end_day > last:
            break
        end = i
        while end + 1 < len(dates) and dates[end + 1] <= end_day:
            end += 1
        deadline_of.append((i, end))
    print(f'起点 {len(deadline_of)} 个（每个看满 {HORIZON} 天）', flush=True)
    out = {}
    for kind, levs in (('e8', E8_LEVS), ('ftmo', FTMO_LEVS)):
        for lev in levs:
            rows = run_lev(kind, lev, dates, deadline_of)
            out[(kind, lev)] = summarize(rows, dates)
            s = out[(kind, lev)]
            print(f'{kind:4} {lev:g}x  爆仓 {s["bust"]:.1%}  funded {s["funded"]:.1%}  '
                  f'出金 {s["pay"]:.1%}  第一笔中位 ${s["med_pay"]:,.0f}  均值 ${s["mean_pay"]:,.0f}  '
                  f'每号期望 ${s["expect"]:,.0f}  通过中位 {s["t_fund"]} 天  出金中位 {s["t_pay"]} 天',
                  flush=True)
    print('\n配平：每个 FTMO 杠杆找爆仓率最接近的 E8 杠杆')
    for fl in FTMO_LEVS:
        fs = out[('ftmo', fl)]
        el, es = min(((lev, out[('e8', lev)]) for lev in E8_LEVS), key=lambda x: abs(x[1]['bust'] - fs['bust']))
        print(f'FTMO {fl:g}x 爆仓 {fs["bust"]:.1%}  ↔  E8 {el:g}x 爆仓 {es["bust"]:.1%}  '
              f'| funded {fs["funded"]:.1%} vs {es["funded"]:.1%}  '
              f'| 出金 {fs["pay"]:.1%} vs {es["pay"]:.1%}  '
              f'| 第一笔中位 ${fs["med_pay"]:,.0f} vs ${es["med_pay"]:,.0f}  '
              f'| 每号期望 ${fs["expect"]:,.0f} vs ${es["expect"]:,.0f}')


if __name__ == '__main__':
    main()
