#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同仓位对比：50K 账户统一按 2 张 MNQ 的名义金额（约 2.29x），最近两年、不打折（同 same_window_2y 口径）。

期货：FundedNext Flex 50K / Lucid Flex 50K / MFFU Rapid 50K 考核和 funded 都用 2 张 MNQ。
永续：Propr Max 50K / Classic 50K 按 2 张 MNQ 的名义金额换算杠杆。
MFFU 另算多名额：几个名额错开 10 个交易日开，任一账户到第 N 次出金转 Live，所有名额同时停（之后到手按 0 计）。

用法：python3 research/align_2mnq_2y.py
"""

from __future__ import annotations

import os as _os
import sys as _sys
ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, ROOT)
_sys.path.insert(0, _os.path.join(ROOT, 'research'))
_os.chdir(ROOT)

import multiprocessing as mp
from dataclasses import replace

import numpy as np

import futures_mffu_check as mc
import futures_prop_study as fps
import perps_prop_vs_ftmo as pvx
import prop_payout_study as pps
import same_window_2y as sw
from futures_prop_analyze import build
from futures_prop_paths import DATA
from futures_prop_plans import PLANS

SLIP = 0.0
LEV_2MNQ = 2 * fps.NC / 50_000
FUT = (('fnf50', '2|2|900'), ('luf50', '2|2|1080'), ('luf50d', '2|2|1080'), ('mfr50', '2|2|1350'))
MFFU_SLOTS = (1, 2, 3, 5)
LIVE_AFTER = (5, 3)
STAGGER = 10

pvx.PLANS['Propr Classic 1-Step 50K'] = dict(pvx.PLANS['Propr Classic 1-Step 200K'], size=50_000, price=495)
PERPS = ('Propr 1-Step Max 50K', 'Propr Classic 1-Step 50K')


def account_events(plan, i, end):
    """一张账户：返回 (购买成本, [(出金日, 到手)], 结束日, 状态)。"""
    if plan.ev is not None:
        st, j = fps.run_eval(plan, i, SLIP, end)
        cost = plan.fee + plan.activation
        if st != 'pass':
            return cost, [], j, st
        fstart = j + 1
    else:
        cost, fstart = plan.fee + plan.activation, i
    if fstart >= end:
        return cost, [], end - 1, 'open'
    st, cash, n_pay, pays, j = fps.run_funded(plan, fstart, SLIP, end)
    out, prev = [], 0.0
    for d, cum in pays:
        out.append((d, cum - prev))
        prev = cum
    return cost, out, j, st


def mffu_multi(spec):
    plan, n_slots, starts, news = spec
    fps.run_eval = mc._eval_news_ok
    fps.run_funded = mc._funded_news_flat if news else mc._orig_funded
    fps.PATHS = mc.P_EV
    res = []
    for i in starts:
        end = min(len(fps.DAYS), i + sw.HORIZON)
        ev, live_day = [], end
        for k in range(n_slots):
            j = i + k * STAGGER
            while j < end:
                cost, pays, e, st = account_events(plan, j, end)
                ev.append((j, -cost))
                ev += pays
                if st == 'live':
                    live_day = min(live_day, e)
                    break
                j = e + 1
        net = sum(v for d, v in ev if d <= live_day)
        res.append((net, live_day < end))
    return spec[:2] + (spec[3], plan.max_payouts), res


def fut_slot(spec):
    key, starts = spec
    plan = build(next(p for p in PLANS if p.key == key.split('|')[0]), key)
    fps.run_eval, fps.run_funded = mc._orig_eval, mc._orig_funded
    fps.PATHS = mc.P_EV
    return key, [fps.run_slot(plan, i, SLIP) for i in starts]


def perps_slot(spec):
    name, lev, starts = spec
    return sw.perps_job((name, lev, starts))


def main():
    fps.load_paths()
    mc.P_EV = fps.PATHS
    days = [m[0] for m in fps.DAYS]
    starts = [i for i in range(0, len(days) - sw.HORIZON + 1, fps.STEP) if days[i] >= sw.WINDOW_FROM]
    print(f'购买日 {len(starts)} 个：{days[starts[0]]} ~ {days[starts[-1]]}；2 张 MNQ 名义 ${2 * fps.NC:,.0f} = 50K × {LEV_2MNQ:.2f}', flush=True)

    pps.MERGED = DATA
    pps.load()
    assert [d for d, _, _ in pps.DAYS] == days
    fd_idx = mc.fomc_days(days)
    with mp.get_context('fork').Pool(6) as pool:
        flat = pool.map(mc._flat_day, [(i, SLIP) for i in fd_idx])
        mc.P_FD = {SLIP: list(mc.P_EV[SLIP])}
        for i, _, out, _ in flat:
            mc.P_FD[SLIP][i] = out
        fut = dict(pool.map(fut_slot, [(f'{k}|{c}', starts) for k, c in FUT]))
    pcts = sorted({pvx.PLANS[n]['fee_pct'] for n in PERPS})
    with mp.get_context('fork').Pool(6) as pool:
        for pct in pcts:
            pps.PATHS[pct] = pool.map(pvx._day_paths_pct, [(i, pct) for i in range(len(pps.DAYS))], chunksize=20)
    with mp.get_context('fork').Pool(6) as pool:
        perps = pool.map(perps_slot, [(n, LEV_2MNQ, starts) for n in PERPS])

    print('\n== 50K、2 张 MNQ 名义，单名额一年（爆了 / 考核失败就重买）')
    for k, c in FUT:
        key = f'{k}|{c}'
        a = np.array(fut[key])
        name = next(p.name for p in PLANS if p.key == k)
        print(f'{name:<28} 单名额净 ${(a[:, 1] - a[:, 0]).mean():>6,.0f}（成本 ${a[:, 0].mean():.0f}，到手 ${a[:, 1].mean():,.0f}，'
              f'买 {a[:, 2].mean():.1f} 次，亏钱名额 {np.mean(a[:, 1] < a[:, 0]):.0%}）')
    for (name, lev, _), one, slt in perps:
        s = fps.summarize(one)
        a = np.array(slt)
        print(f'{name:<28} 单名额净 ${(a[:, 1] - a[:, 0]).mean():>6,.0f}（成本 ${a[:, 0].mean():.0f}，到手 ${a[:, 1].mean():,.0f}，'
              f'买 {a[:, 2].mean():.1f} 次，亏钱名额 {np.mean(a[:, 1] < a[:, 0]):.0%}）'
              f' | 买一次：通过 {s["passed"]:.0%} 有出金 {s["p_pay"]:.0%}')

    base = {p.key: p for p in PLANS}
    specs = []
    for key, cfg in (('mfr50', '2|2|1350'), ('mfr100', '4|2|2700')):
        p0 = build(base[key], f'{key}|{cfg}')
        for n in LIVE_AFTER:
            for k in MFFU_SLOTS:
                if key == 'mfr100' and k > 3:
                    continue
                specs.append((replace(p0, max_payouts=n), k, starts, True))
    with mp.get_context('fork').Pool(6) as pool:
        out = pool.map(mffu_multi, specs)
    print(f'\n== MFFU 多名额（FOMC 空仓；名额错开 {STAGGER} 个交易日开；任一账户转 Live 全部停）')
    for (plan, k, news, n), res in out:
        nets = np.array([r[0] for r in res])
        live = np.mean([r[1] for r in res])
        print(f'{plan.name:<16} 第 {n} 次出金转 Live  {k} 个名额  一年合计净 ${nets.mean():>7,.0f}  '
              f'（每名额 ${nets.mean() / k:,.0f}，一年内转 Live {live:.0%}）')


if __name__ == '__main__':
    main()
