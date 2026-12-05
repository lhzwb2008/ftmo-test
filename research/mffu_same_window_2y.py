#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MFFU Rapid 加回 FOMC 空仓、转 Live 两条规则，按 same_window_2y 的口径重算（最近两年、不打折、47 个购买日）。

用法：python3 research/mffu_same_window_2y.py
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
import prop_payout_study as pps
from futures_prop_analyze import build
from futures_prop_paths import DATA
from futures_prop_plans import PLANS
from same_window_2y import HORIZON, WINDOW_FROM

SLIP = 0.0
CASES = (('mfr100', '4|2|2700'), ('mfr50', '3|1|1350'))


def main():
    fps.load_paths()
    mc.P_EV = fps.PATHS
    days = [m[0] for m in fps.DAYS]
    fd_idx = mc.fomc_days(days)
    pps.MERGED = DATA
    pps.load()
    assert [d for d, _, _ in pps.DAYS] == days
    with mp.get_context('fork').Pool(6) as pool:
        flat = pool.map(mc._flat_day, [(i, SLIP) for i in fd_idx])
    mc.P_FD = {SLIP: list(mc.P_EV[SLIP])}
    for i, _, out, _ in flat:
        mc.P_FD[SLIP][i] = out
    idx = [i for i in range(0, len(days) - HORIZON + 1, fps.STEP) if days[i] >= WINDOW_FROM]
    print(f'购买日 {len(idx)} 个：{days[idx[0]]} ~ {days[idx[-1]]}', flush=True)
    plans = {p.key: p for p in PLANS}
    specs, labels = [], []
    for key, cfg in CASES:
        base = build(plans[key], f'{key}|{cfg}')
        for tag, p, news in (('原模型', base, False), ('FOMC 空仓', base, True),
                             ('FOMC 空仓 + 第 5 次出金转 Live', replace(base, max_payouts=5), True),
                             ('FOMC 空仓 + 第 3 次出金转 Live', replace(base, max_payouts=3), True)):
            labels.append((p.name, tag))
            specs.append((p, SLIP, idx, news))
    with mp.get_context('fork').Pool(6) as pool:
        out = pool.map(mc.slot_job, specs)
    for (name, tag), rows in zip(labels, out):
        a = np.array(rows)
        print(f'{name:<16} {tag:<28} 单名额净 ${(a[:, 1] - a[:, 0]).mean():>6.0f}（成本 ${a[:, 0].mean():.0f}，'
              f'到手 ${a[:, 1].mean():.0f}，一年内转 Live {np.mean(a[:, 3]):.0%}）')


if __name__ == '__main__':
    main()
