#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""期货 prop 与永续 prop：最近两年行情、不打折、同一口径。

购买日：2024-11-14 至 2025-10-27，每 5 个交易日一个（47 个）。
每个购买日往后看满 252 个交易日，行情落在 2024-11-14 至 2026-11-02。
不额外加滑点。期货仍收每张来回 $1.24；永续仍收各家手续费。
出金/成本 = 这一年内到手 ÷ 报名费（含失败样本，不重买）。
单名额净 = 同一个名额爆了或考核失败就立刻重买，252 个交易日内到手减成本。
"""

from __future__ import annotations

import os as _os
import sys as _sys
ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, ROOT)
_sys.path.insert(0, _os.path.join(ROOT, 'research'))
_os.chdir(ROOT)

import multiprocessing as mp
import pickle
from datetime import date

import numpy as np

import futures_prop_study as fps
import perps_prop_vs_ftmo as pvx
import prop_payout_study as pps
from futures_prop_analyze import build
from futures_prop_plans import PLANS as FPLANS

WINDOW_FROM = date(2024, 11, 11)
SLIP = 0.0
HORIZON = 252
USE = ('fnf50', 'fnf100', 'fnf150', 'luf50', 'luf50d', 'mfr50', 'mfr100')
LIVE = {
    'fnf50': 'fnf50|2|2|900', 'fnf100': 'fnf100|3|3|0', 'fnf150': 'fnf150|3|2|0',
    'luf50': 'luf50|3|3|1080', 'luf50d': 'luf50d|1|1|1080',
    'mfr50': 'mfr50|3|1|1350', 'mfr100': 'mfr100|4|2|2700',
}
# 同时持有的 funded 账户上限（张）
SLOTS = {
    'fnf50': 5, 'fnf100': 5, 'fnf150': 5,
    'luf50': 5, 'luf50d': 5,
    'mfr50': 5, 'mfr100': 3,
}


def futures_table(rows, idx):
    out = []
    for plan in FPLANS:
        if plan.key not in USE:
            continue
        keys = [k for (k, s) in rows if s == SLIP and k.split('|')[0] == plan.key]
        scored = []
        for k in keys:
            sub = [rows[(k, SLIP)][i] for i in idx]
            s = fps.summarize(sub)
            scored.append((s['ratio'], k, s))
        scored.sort(key=lambda x: -x[0])
        out.append((plan, scored))
    return out


def slot_job(spec):
    key, starts = spec
    plan = build(next(p for p in FPLANS if p.key == key.split('|')[0]), key)
    return key, [fps.run_slot(plan, i, SLIP) for i in starts]


def perps_job(spec):
    name, lev, starts = spec
    pvx.STOP_BUFFER = 1.0
    p = pvx.PLANS[name]
    dates = [d for d, _, _ in pps.DAYS]
    eng = pps.Engine(lev, float(p['size']), p['fee_pct'], daily_stop=1.0)
    acct = pvx.Acct(p, eng)
    rows, slots = [], []
    for i in starts:
        end = i + HORIZON - 1
        slots.append(_slot(acct, i, end, dates))
        rows.append(_once(acct, i, end, dates))
    return spec, rows, slots


def _once(acct, i, end, dates):
    p = acct.p
    st, e = acct.evaluate(i, end)
    cost = p['price']
    if st != 'pass':
        return dict(st='fail' if st == 'fail' else 'open', cost=cost, cash=0.0, n_pay=0,
                    first=None, pass_days=None, end=e)
    k = e + 1
    if k > end:
        return dict(st='open', cost=cost, cash=0.0, n_pay=0, first=None,
                    pass_days=(dates[e] - dates[i]).days, end=end)
    fst, cash, _, fj, n_pay, fe = acct.funded(k, end, dates)
    if p['refund'] and fj is not None:
        cash += cost
    first = (dates[fj] - dates[i]).days if fj is not None else None
    return dict(st='bust' if fst == 'bust' else 'alive', cost=cost, cash=cash, n_pay=n_pay,
                first=first, pass_days=(dates[e] - dates[i]).days, end=fe)


def _slot(acct, i, end, dates):
    cost = cash = 0.0
    n = 0
    j = i
    while j <= end:
        n += 1
        r = _once(acct, j, end, dates)
        cost += r['cost']
        cash += r['cash']
        if r['st'] in ('alive', 'open'):
            break
        j = r['end'] + 1
    return cost, cash, n


def main():
    obj = pickle.load(open('reports/futures_prop_study.pkl', 'rb'))
    rows = obj['rows']
    fps.load_paths()
    dates = [d[0] for d in fps.DAYS]
    n_rows = len(next(iter(rows.values())))
    starts_all = list(range(0, n_rows * fps.STEP, fps.STEP))
    assert dates[starts_all[0]] == date(2020, 1, 2)
    idx = [k for k, i in enumerate(starts_all) if dates[i] >= WINDOW_FROM and i + HORIZON <= len(dates)]
    day_idx = [starts_all[k] for k in idx]
    print(f'购买日 {len(idx)} 个：{dates[day_idx[0]]} ~ {dates[day_idx[-1]]}，'
          f'每个看到 {dates[day_idx[-1] + HORIZON - 1]}', flush=True)

    picked = futures_table(rows, idx)
    slot_keys = []
    lines = ['== 期货：不打折，这一年买一次（含失败）']
    for plan, scored in picked:
        show = scored[:3]
        live = LIVE[plan.key]
        if live not in [k for _, k, _ in show]:
            show.append(next(x for x in scored if x[1] == live))
        for ratio, k, s in show:
            mark = '最优' if k == scored[0][1] else ('在跑' if k == live else '')
            _, ne, nf, cap = k.split('|')
            cfg = f'考核 {ne} / funded {nf}' + (f' / 帽 ${cap}' if cap != '0' else '')
            lines.append(f'{plan.name:<28} {cfg:<28} {mark:<4} 成本 ${s["cost"]:.0f} 到手 ${s["cash"]:.0f} '
                         f'出金/成本 {s["ratio"]:5.1f} 通过 {s["passed"]:.0%} 有出金 {s["p_pay"]:.0%} '
                         f'首次 {s["first_med"]:.0f} 天 funded爆 {s["bust_f"]:.0%}')
            if k == scored[0][1] or k == live:
                slot_keys.append(k)
    slot_keys = list(dict.fromkeys(slot_keys))
    with mp.get_context('fork').Pool(6) as pool:
        slot_res = dict(pool.map(slot_job, [(k, day_idx) for k in slot_keys]))
    lines.append('\n== 期货：单名额 252 个交易日内爆了重买')
    fut_rank = []
    for plan, scored in picked:
        for tag, k in (('最优', scored[0][1]), ('在跑', LIVE[plan.key])):
            a = np.array(slot_res[k])
            net = (a[:, 1] - a[:, 0]).mean()
            _, ne, nf, cap = k.split('|')
            cfg = f'考核 {ne} / funded {nf}' + (f' / 帽 ${cap}' if cap != '0' else '')
            lines.append(f'{plan.name:<28} {cfg:<28} {tag:<4} 净 ${net:.0f} '
                         f'（成本 ${a[:, 0].mean():.0f}，到手 ${a[:, 1].mean():.0f}，买 {a[:, 2].mean():.1f} 次）')
            if tag == '最优':
                fut_rank.append((net, plan, k, scored[0][2]))

    pps.MERGED = 'reports/qqq_minutes_futures_study.csv'
    pps.DATA_START = date(2019, 11, 1)
    pps.SIM_START = date(2020, 1, 1)
    pps.load()
    pdates = [d for d, _, _ in pps.DAYS]
    assert pdates == dates, (pdates[0], dates[0], len(pdates), len(dates))
    pcts = sorted({p['fee_pct'] for p in pvx.PLANS.values()})
    with mp.get_context('fork').Pool(6) as pool:
        for pct in pcts:
            pps.PATHS[pct] = pool.map(pvx._day_paths_pct, [(i, pct) for i in range(len(pps.DAYS))], chunksize=20)
            print(f'  永续路径 {pct:.5%} 完成', flush=True)
    specs = [(name, lev, day_idx) for name in pvx.PLANS for lev in pvx.LEVS]
    res = {}
    with mp.get_context('fork').Pool(6) as pool:
        for spec, one, slt in pool.imap_unordered(perps_job, specs):
            res[(spec[0], spec[1])] = (one, slt)
    lines.append('\n== 永续 / FTMO：不打折，同一批购买日，官方线触线即爆')
    perp_rank = []
    for name in pvx.PLANS:
        best = None
        for lev in pvx.LEVS:
            one, slt = res[(name, lev)]
            s = fps.summarize(one)
            a = np.array(slt)
            net = (a[:, 1] - a[:, 0]).mean()
            lines.append(f'{name:<28} {lev:>4g}x  成本 ${s["cost"]:.0f} 到手 ${s["cash"]:.0f} '
                         f'出金/成本 {s["ratio"]:5.1f} 通过 {s["passed"]:.0%} 有出金 {s["p_pay"]:.0%} '
                         f'首次 {s["first_med"]:.0f} 天 funded爆 {s["bust_f"]:.0%} | 单名额净 ${net:.0f} '
                         f'（买 {a[:, 2].mean():.1f} 次）')
            if best is None or s['ratio'] > best[0]:
                best = (s['ratio'], lev, s, net)
        perp_rank.append((best[3], name, best[1], best[2]))
    lines.append('\n== 按单名额净排序（期货取这一窗口出金/成本最高的张数）')
    board = []
    for net, plan, k, s in fut_rank:
        board.append((net * SLOTS[plan.key], net, SLOTS[plan.key], plan.name, k, s['ratio'], s['cost']))
    size_of = {n: pvx.PLANS[n]['size'] for n in pvx.PLANS}
    cap_of = pvx.MAX_FUNDED
    for net, name, lev, s in perp_rank:
        nslot = int(cap_of[name] // size_of[name])
        board.append((net * nslot, net, nslot, f'{name} {lev:g}x', '', s['ratio'], s['cost']))
    for total, net, nslot, name, k, ratio, cost in sorted(board, key=lambda x: -x[0]):
        lines.append(f'{name:<36} 出金/成本 {ratio:5.1f} 单名额净 ${net:>7,.0f} × {nslot} 张 = ${total:>8,.0f}  报名费 ${cost:.0f}')
    txt = '\n'.join(lines)
    open('reports/same_window_2y.txt', 'w').write(txt + '\n')
    print(txt)


if __name__ == '__main__':
    main()
