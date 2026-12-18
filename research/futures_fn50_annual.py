#!/usr/bin/env python3
"""FundedNext Flex 50K 年度现金流。只读历史数据，不加载实盘程序。

python3 research/futures_fn50_annual.py [QQQ分钟CSV]
从当前 funded 状态开始，同时统计本户和串行重考一个名额两种结果。
所有盈亏、回撤和提现按整数美分计算，名义分母 50K 仅用于比较。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

import futures_fn50_first_payout as fn

PLAN = fn.PLAN
HORIZON = 252
FEE = 8499
MAX_REWARDS = 15
CAPS = (0, 200, 225, 250, 275, 300, 350, 400, 500, 600, 750, 900, 1000, 1200, 1500, 2000)
CHOICES = [(n, cap) for n in (1, 2) for cap in CAPS]
REPORT = fn.ROOT / 'reports' / 'fn50_annual'


@dataclass(frozen=True)
class Policy:
    name: str
    normal: tuple
    first: tuple = ()       # 仅当前账户第一次出金前
    after: tuple = ()       # 仅本户完成首笔后
    above: int = 0          # 日初账户留存盈利达到此值时启用 250 止盈
    new_first: tuple = ()   # 重考后新 funded 的第一次出金前
    request: int = 1500     # 仅本户第一次申请金额上限，用来比较首次申请后剩余的亏损空间


POLICIES = [Policy(f"{n}张/{cap or '不限'}", (n, cap)) for n, cap in CHOICES]
for qty in (1, 2):
    for first in ((1, 250), (2, 250), (1, 0), (1, 900)):
        if first == (qty, 0):
            continue
        POLICIES.append(Policy(f"首笔{first[0]}张/{first[1] or '不限'}→{qty}张/不限", (qty, 0), first))
    for threshold in (1500, 2000, 3000, 4500):
        POLICIES.append(Policy(f'{qty}张/留存≥{threshold}时止盈250', (qty, 0), above=threshold))
for cap in (300, 400, 500, 750, 900, 1000, 1200, 1500):
    POLICIES.append(Policy(f'首笔2张/{cap}→2张/不限', (2, 0), (2, cap)))
POLICIES += [
    Policy('每户首笔2张/250→2张/不限', (2, 0), (2, 250), new_first=(2, 250)),
    Policy('每户首笔2张/250→2张/1500', (2, 1500), (2, 250), new_first=(2, 250)),
    Policy('首笔2张/250→2张/1500', (2, 1500), (2, 250)),
    Policy('首笔2张/250→2张/留存≥3000时止盈250', (2, 0), (2, 250), above=3000),
    Policy('首笔1张/250→1张/1000', (1, 1000), (1, 250)),
    Policy('当前1张/不限→重考后2张/不限', (2, 0), (1, 0), (1, 0)),
    Policy('当前首笔1张/250→本户1张/不限→重考后2张/不限', (2, 0), (1, 250), (1, 0)),
    Policy('当前1张/900→重考后2张/不限', (2, 0), (1, 900), (1, 900)),
    Policy('当前1张/1000→重考后2张/不限', (2, 0), (1, 1000), (1, 1000)),
]
for later in (0, 1500):
    for request in (250, 500, 750, 1000):
        POLICIES.append(Policy(f"首笔2张/250申请至多{request}→2张/{later or '不限'}", (2, later), (2, 250), request=request))


def daily_paths(signals, execution):
    """按交易日 × 方案保存收盘净利和当日最低净值相对日初的变化。"""
    values = [np.stack([fn.replay_day(day, n, execution, CAPS) for day in signals], axis=1) for n in (1, 2)]
    return np.rint(np.concatenate(values, axis=2) * 100).astype(np.int64)


def challenge(signals, days, daily, execution):
    """每个起点只跑一张挑战，返回下一阶段可启动的行号与是否通过。

    挑战 2 张、日内含浮利 900 即停。累计 2750 是程序盘中退出缓冲；
    平台收盘按实际净利 2500 和 40% 判定是否通过。
    """
    n = len(signals)
    end = np.full(n, n)
    passed = np.zeros(n, bool)
    pnl, low = daily[:, :, CHOICES.index((2, 900))]
    for i in range(n):
        profit = best = count = 0
        floor = -int(PLAN.ev.dd * 100)
        last = days[i] - 1
        for k in range(i, min(n, i + HORIZON)):
            traded = bool(signals[k][1])
            if days[k] - last - int(traded) >= 30:
                end[i] = k + 1
                break
            if not traded:
                continue
            last = days[k]
            delta, worst = pnl[k], low[k]
            # 若离目标更近，以模拟端能同时满足一致性和缓冲的触发点提前停手。
            target = max(275000, (5 * best + 1) // 2) - profit
            if 0 < target < 90000 and count >= 2:
                result = fn.replay_day(signals[k], 2, execution, (target / 100,))
                delta, worst = (round(x[0] * 100) for x in result)
            if profit + worst <= floor:
                end[i] = k + 1
                break
            count += 1
            profit += delta
            best = max(best, delta)
            floor = max(floor, min(10000, profit - 150000))
            if profit >= 250000 and 5 * best <= 2 * profit and count >= 3:
                end[i], passed[i] = k + 1, True
                break
    return end, passed


@dataclass
class Runs:
    end: np.ndarray
    when: np.ndarray
    cash: np.ndarray


def funded(days, traded, daily, existing, policies=POLICIES, cycle_only=False, pause=0):
    """并行从每一个交易日发起一张账户。第五笔后结束，超观察期余款不变现。"""
    n = len(days)
    shape = (n, len(policies))
    base = fn.CURRENT if existing else fn.NEW
    profit = np.full(shape, round(base.profit * 100), dtype=np.int64)
    floor = np.full(shape, round(base.floor * 100), dtype=np.int64)
    wins = np.full(shape, base.wins)
    paid = np.zeros(shape, dtype=int)
    cycle_start = np.zeros_like(profit)
    wait_until = np.zeros_like(profit)
    last = np.repeat((days - 1)[:, None], len(policies), axis=1)
    if existing:
        last[1:] = days[:-1, None]
    out = Runs(np.full(shape, n), np.full((*shape, 5), n), np.zeros((*shape, 5), dtype=np.int64))
    first = np.array([CHOICES.index((p.first if existing else p.new_first) or p.normal) for p in policies])
    limit = np.array([p.request * 100 if existing else 150000 for p in policies])
    regular = np.array([CHOICES.index(p.after if existing and p.after else p.normal) for p in policies])
    above = np.array([p.above * 100 if p.above else np.iinfo(np.int64).max for p in policies])
    capped = np.array([CHOICES.index((p.normal[0], 250)) for p in policies])
    pnl, low = daily
    for step in range(min(n, HORIZON)):
        rows, cols = np.nonzero(out.end[:n - step] == n)
        if not len(rows):
            break
        ix = (rows, cols)
        j = rows + step
        live = (j >= wait_until[ix]) & traded[j]
        inactive = days[j] - last[ix] - live.astype(int) >= 30
        last[ix] = np.where(live, days[j], last[ix])
        selected = np.where(paid[ix] == 0, first[cols], regular[cols])
        selected = np.where(profit[ix] >= above[cols], capped[cols], selected)
        breached = inactive | (live & (profit[ix] + low[j, selected] <= floor[ix]))
        out.end[rows[breached], cols[breached]] = j[breached] + 1
        change = np.where(live, pnl[j, selected], 0)
        profit[ix] += change
        wins[ix] += change >= 20000
        floor[ix] = np.maximum(floor[ix], np.minimum(10000, profit[ix] - 150000))
        cycle = profit[ix] - cycle_start[ix]
        ceiling = np.where(paid[ix] == 0, limit[cols], 150000)
        amount = np.minimum(ceiling, (cycle if cycle_only else profit[ix]) // 2)
        qualified = (~breached & (wins[ix] >= 5) & (cycle >= 50000) & (amount >= 25000))
        q = (rows[qualified], cols[qualified])
        payout = amount[qualified]
        event = (*q, paid[q])
        out.when[event] = j[qualified]
        out.cash[event] = (payout * 95 + 50) // 100
        profit[q] -= payout
        cycle_start[q] = profit[q]
        wins[q] = 0
        floor[q] = 10000
        wait_until[q] = j[qualified] + pause + 1
        paid[q] += 1
        done = paid[q] == 5
        out.end[q[0][done], q[1][done]] = j[qualified][done] + 1
    return out


def portfolio(current, fresh, evaluation, horizon=HORIZON, pause=0):
    """串行一个名额。只在本户结束后重购，独立记录本户和全部账户的分成。"""
    n, m = current.end.shape
    if not 0 < horizon <= n:
        raise ValueError('数据不足一个完整观察期')
    shapes = (n - horizon + 1, m)
    buys = np.zeros(shapes, int)
    count = np.zeros(shapes, int)
    cash = np.zeros(shapes, np.int64)
    stop = np.arange(shapes[0])[:, None] + horizon
    until, passed = evaluation
    row, col = np.indices(shapes)
    cur = current
    start = row
    while row.size:
        valid = cur.when[start, col] < stop[row, 0, None]
        valid &= np.arange(5) < (MAX_REWARDS - count[row, col])[..., None]
        count[row, col] += valid.sum(axis=-1)
        cash[row, col] += (valid * cur.cash[start, col]).sum(axis=-1)
        if cur is current:
            original = cash.copy()
            n_original = count.copy()
        nxt = cur.end[start, col] + pause
        keep = (nxt < stop[row, 0]) & (count[row, col] < MAX_REWARDS)
        row, col, nxt = row[keep], col[keep], nxt[keep]
        if not len(row):
            break
        start = np.full(len(row), n)
        pending = np.arange(len(row))
        while len(pending):
            buys[row[pending], col[pending]] += 1
            ok = passed[nxt]
            nxt = until[nxt] + pause
            start[pending[ok]] = nxt[ok]
            again = ~ok & (nxt < stop[row[pending], 0])
            pending, nxt = pending[again], nxt[again]
        keep = start < stop[row, 0]
        row, col, start = row[keep], col[keep], start[keep]
        cur = fresh
    return original, n_original, cash, count, buys


def summarize(dates, scenario, current, result, policies=POLICIES):
    original, n_original, cash, count, buys = result
    n = len(original)
    days = dates.to_numpy(dtype='datetime64[D]').astype(int)
    records = []
    periods = [('2015–2019', '2015', '2020'), ('2020–2024', '2020', '2025'),
               ('2025起', '2025', None), ('2020起', '2020', None), ('全样本', '2015', None)]
    for period, begin, end in periods:
        mask = dates[:n] >= begin
        if end:
            mask &= dates[HORIZON - 1:] < end
        starts = np.flatnonzero(mask)
        if not len(starts):
            continue
        for j, policy in enumerate(policies):
            paid = n_original[mask, j]
            success = starts[paid > 0]
            wait = days[current.when[success, j, 0]] - days[success] + 1
            single = original[mask, j] / 100
            fees = buys[mask, j] * FEE / 100
            net = cash[mask, j] / 100 - fees
            records.append(dict(
                情景=scenario, 行情=period, 方案=policy.name, 起点数=len(starts),
                起始日=dates[starts[0]].date(), 最后起点=dates[starts[-1]].date(), 最后交易日=dates[starts[-1] + HORIZON - 1].date(),
                首提数=len(success), 首提率=len(success) / len(starts), 三十日内首提率=(wait <= 30).sum() / len(starts),
                首提成功自然日中位=np.median(wait) if len(wait) else np.nan,
                首提成功时均额=current.cash[success, j, 0].mean() / 100 if len(wait) else np.nan,
                本户五次率=(paid == 5).mean(), 本户平均次数=paid.mean(),
                本户年均分成=single.mean(), 本户中位=np.median(single), 本户名义收益率=single.mean() / PLAN.size,
                平均重购数=buys[mask, j].mean(), 平均重购费=fees.mean(), 全年平均次数=count[mask, j].mean(),
                重考年均净额=net.mean(), 重考名义收益率=net.mean() / PLAN.size,
                重考中位=np.median(net), 重考下十分位=np.quantile(net, .1), 重考全年亏损率=(net < 0).mean(),
                原价重考年均净额=(cash[mask, j] - buys[mask, j] * 14199).mean() / 100))
    return records


def study(dates, signals):
    days = dates.to_numpy(dtype='datetime64[D]').astype(int)
    traded = np.array([bool(paths) for _, paths in signals])
    records = []
    # 除另有说明，达标后下次开仓前即申请，取最大允许额度。
    scenarios = [('基准', fn.Execution(), False, 0), ('只取本轮利润的一半', fn.Execution(), True, 0),
                 ('切换和出金各停一天', fn.Execution(), False, 1), ('高滑点', fn.Execution(slip=4), False, 0),
                 ('延迟3分钟', fn.Execution(delay=3), False, 0), ('延迟5分钟', fn.Execution(delay=5), False, 0),
                 ('低名义', fn.Execution(notional=48000), False, 0),
                 ('高名义', fn.Execution(notional=60000), False, 0)]
    previous = None
    for scenario, execution, cycle_only, pause in scenarios:
        if execution != previous:
            daily = daily_paths(signals, execution)
            evaluation = challenge(signals, days, daily, execution)
            previous = execution
        current, fresh = (funded(days, traded, daily, existing, cycle_only=cycle_only, pause=pause) for existing in (True, False))
        result = portfolio(current, fresh, evaluation, pause=pause)
        records.extend(summarize(dates, scenario, current, result))
        print(f'{scenario}完成', flush=True)
    return pd.DataFrame(records)


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else fn.DATA
    dates, signals = fn.load_signals(path)
    print(f'数据 {path}，{dates[0].date()} 至 {dates[-1].date()}，共 {len(dates)} 个交易日', flush=True)
    table = study(dates, signals)
    REPORT.parent.mkdir(exist_ok=True)
    table.to_csv(REPORT.with_suffix('.csv'), index=False, float_format='%.6f', encoding='utf-8-sig')
    base = table.query("情景 == '基准' and 行情 == '2020起'")
    print(base[base.方案.str.startswith(('2张', '首笔2张/'))][
        ['方案', '起点数', '首提率', '本户五次率', '本户年均分成', '本户名义收益率', '重考年均净额', '重考名义收益率']].round(4).to_string(index=False))


if __name__ == '__main__':
    main()
