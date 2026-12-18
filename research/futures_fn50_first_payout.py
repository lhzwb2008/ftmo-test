#!/usr/bin/env python3
"""Flex 50K，已有 funded 账户离首笔出金还有多远？

从仓库根目录运行 python3 research/futures_fn50_first_payout.py [QQQ分钟CSV]。
只做离线研究。使用现行 QQQ 信号，用固定的当下 MNQ 名义回放历史百分比波动。
不把该代理当作实际期货逐笔成交，不涉及考核，也不模拟第二次及以后的出金。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import strategy_params as sp  # noqa: E402
from backtest import (  # noqa: E402
    apply_k_bounds, compute_daily_trend_features, compute_entry_trend_pass_series,
    quiet_open_multipliers, simulate_day,
)
from futures_prop_plans import PLANS  # noqa: E402

PLAN = next(p for p in PLANS if p.key == 'fnf50')
DATA = ROOT.parent / 'Quantra/experiments/regime_delever_study/data/qqq_2014_now.csv'
REPORT = ROOT / 'reports' / 'fn50_first_payout'
CHECKS = tuple(f'{t // 60:02d}:{t % 60:02d}' for t in range(580, 941, 15))
CAPS = (0, 200, 210, 220, 225, 230, 240, 250, 260, 275, 300, 325, 350, 400, 450, 500, 600, 750, 900, 1200, 1500)
FEE = 1.88  # 每张往返，按后台日历的毛利与净利差额估计


@dataclass(frozen=True)
class Account:
    profit: float
    floor: float  # 相对起始 50K
    wins: int


CURRENT = Account(1779.22, 100, 1)
NEW = Account(0, -PLAN.fd.dd, 0)


@dataclass(frozen=True)
class Execution:
    notional: float = 54000  # MNQ 约 27,000 点 × 2 美元
    slip: float = 1.0        # 每张每边，美元
    delay: int = 1           # 达标后再等几根分钟线平仓


def load_signals(path):
    """用前一交易日同分钟波幅画通道。半日市和之后第一个交易日保留在时间轴，禁止交易。"""
    gates = (sp.ENABLE_ENTRY_TREND_FILTER, sp.ENABLE_SIGMA_FILTER, sp.ENABLE_RANGE1_FILTER)
    if sp.LOOKBACK_DAYS != 1 or sp.ENABLE_K_SIDE_ADJUSTMENT or sp.USE_VWAP or not all(gates):
        raise ValueError('请核对策略参数变化后再重测，本脚本使用单日波幅、固定 K、无 VWAP、三项门控')
    cfg = dict(K1=sp.K1, K2=sp.K2, trading_end_time=(15, 40), max_positions_per_day=10,
               slippage_per_share=0, enable_transaction_fees=False,
               enable_trailing_take_profit=sp.ENABLE_TRAILING_TAKE_PROFIT,
               trailing_tp_activation_pct=sp.TRAILING_TP_ACTIVATION_PCT,
               trailing_tp_callback_pct=sp.TRAILING_TP_CALLBACK_PCT,
               entry_trend_filter=[{'metric': 'er5', 'min': sp.ENTRY_TREND_ER5_MIN},
                                   {'metric': 'range1', 'max': sp.ENTRY_TREND_RANGE1_MAX},
                                   {'metric': 'sigma', 'min': sp.ENTRY_TREND_SIGMA_MIN}],
               quiet_open_half_position=sp.QUIET_OPEN_HALF_POSITION,
               quiet_open_lookback_days=sp.QUIET_OPEN_LOOKBACK_DAYS,
               quiet_open_rel_threshold=sp.QUIET_OPEN_REL_THRESHOLD,
               quiet_open_position_mult=sp.QUIET_OPEN_POSITION_MULT)
    raw = pd.read_csv(path, parse_dates=['DateTime']).sort_values('DateTime')
    raw['Date'] = raw.DateTime.dt.normalize()
    raw['Time'] = raw.DateTime.dt.strftime('%H:%M')
    raw = raw[raw.Time.between('09:30', '15:59')].reset_index(drop=True)
    if raw.DateTime.duplicated().any() or raw[['Open', 'High', 'Low', 'Close']].isna().any().any():
        raise ValueError('时间戳重复或行情缺失')
    quiet, _ = quiet_open_multipliers(raw, cfg)
    quiet = quiet or {}
    by_day = raw.groupby('Date')
    opens = by_day.Open.first()
    prev = by_day.Close.last().shift()
    # 缩短交易日通过缺少完整午盘识别，不用正常交易日的未来成交量判断是否开仓。
    short = by_day.size() < 360
    valid = ~(short | short.shift(fill_value=True))
    features = compute_daily_trend_features(raw).set_index('Date')
    checks = raw.loc[raw.Time.isin(CHECKS)].copy()
    checks['upper_ref'] = checks.Date.map(np.maximum(opens, prev))
    checks['lower_ref'] = checks.Date.map(np.minimum(opens, prev))
    for col in ('trend_er5', 'trend_range1'):
        checks[col] = checks.Date.map(features[col])
    noise = (checks.pivot(index='Date', columns='Time', values='Close').reindex(opens.index)
             .div(opens, axis=0).sub(1).abs().shift(1))
    checks['sigma'] = noise.to_numpy()[noise.index.get_indexer(checks.Date), noise.columns.get_indexer(checks.Time)]
    checks = apply_k_bounds(checks, cfg)
    checks['entry_trend_pass'] = compute_entry_trend_pass_series(checks, cfg)
    signals = []
    dates = []
    # 只在 15 分钟检查点产生信号，其间每分钟的原始价另作权益和止盈回放。
    quotes = raw[['Close', 'Low', 'High']].to_numpy()
    for day, group in checks.groupby('Date'):
        if day < max(pd.Timestamp('2015-01-01'), opens.index[20]):
            continue
        dates.append(day)
        paths = []
        signals.append((quiet.get(day, 1.0), paths))
        if not valid[day] or len(group) != len(CHECKS) or group.sigma.isna().any():
            continue
        trades = simulate_day(group, prev[day], CHECKS, 1, cfg, PLAN.size)[0]
        for trade in trades:
            a, b = group.index[group.DateTime.isin([trade['entry_time'], trade['exit_time']])]
            direction = 1 if trade['side'] == 'Long' else -1
            # 入场在检查分钟收盘。排除该分钟，包含出场分钟及其最差价。
            ret = (quotes[a + 1:b + 1] - quotes[a, 0]) * direction / opens[day]
            paths.append((ret[:, 0], ret[:, 1 if direction == 1 else 2]))
    return pd.DatetimeIndex(dates), signals


def replay_day(signal, size, execution, caps=CAPS):
    """对所有止盈档同时找出首次触发时刻、平仓净值和截至成交的最低权益。第 0 档不限盈。"""
    mult, trades = signal
    n = max(1, int(size * mult))
    gross = 0.0
    side_cost = n * (FEE / 2 + execution.slip)
    pnl = np.zeros(len(caps))
    low = np.zeros(len(caps))
    targets = np.array(caps, dtype=float)
    targets[targets == 0] = np.inf
    active = np.ones(len(caps), dtype=bool)
    for i, (close, adverse) in enumerate(trades):
        # 对齐模拟端，信号取 QQQ 估算当日已实现+浮动毛利；平台达标按扣费后净利。
        mark = gross + close * n * execution.notional
        trough = gross + adverse * n * execution.notional - (2 * i + 1) * side_cost
        first = np.searchsorted(np.maximum.accumulate(mark), targets)
        out = np.minimum(first + execution.delay, len(close) - 1)
        # 原信号先平仓则不再延迟。日内触亏损线的判定优先于该分钟收盘止盈。
        net = mark[out] - 2 * (i + 1) * side_cost
        pnl[active] = net[active]
        worst = np.minimum(np.minimum.accumulate(trough)[out], net)
        low[active] = np.minimum(low[active], worst[active])
        active &= first >= len(close)
        gross = mark[-1]
    return np.round(pnl, 2), np.round(low, 2)


# 对照组包括全程固定止盈、接近首提时才止盈、利润回吐后取消上限。
POLICIES = [('固定', v) for v in CAPS] + [
    (name, v) for name in ('仅差1天', '仅差2天内', '净利≥1000', '净利≥1500', '净利≥2000') for v in (225, 250, 275, 300)
]


def simulate(dates, active, daily, account, horizon=126, policies=POLICIES):
    """所有起点同一长度，按日初状态决定当日策略。首提、触线和超期均为吸收状态。"""
    n = len(dates) - horizon + 1
    if n <= 0:
        raise ValueError('数据不足一个完整观察期')
    starts = np.arange(n)
    days = dates.to_numpy(dtype='datetime64[D]').astype(int)
    # 每个起点假定刚计入上个交易日的交易；新 funded 则从第一个观察日开始计时。
    prev = days[starts] - 1 if account == NEW else np.r_[days[0] - 1, days[starts[1:] - 1]]
    specs = np.array([CAPS.index(v) for _, v in policies])
    need = np.array([{'仅差1天': 4, '仅差2天内': 3}.get(p, 0) for p, _ in policies])
    cushion = np.array([int(p.split('≥')[-1]) if '≥' in p else -np.inf for p, _ in policies])
    shape = (n, len(policies))
    profit = np.full(shape, account.profit, dtype=float)
    floor = np.full(shape, account.floor, dtype=float)
    wins = np.full(shape, account.wins, dtype=int)
    status = np.zeros(shape, dtype=np.int8)  # 1 首提，-1 触线，-2 停用，0 截止仍在交易
    wait = np.zeros(shape, dtype=int)
    cash = np.zeros(shape)
    pnl, worst = daily
    for k in range(horizon):
        idx = starts + k
        inactive = days[idx] - prev - active[idx].astype(int) >= 30
        prev = np.where(active[idx], days[idx], prev)
        status[(status == 0) & inactive[:, None]] = -2
        rows, cols = np.nonzero(status == 0)
        if not len(rows):
            break
        ix = (rows, cols)
        selector = np.where((wins[ix] >= need[cols]) & (profit[ix] >= cushion[cols]), specs[cols], 0)
        risk_idx = (idx[rows], selector)
        lost = np.round(profit[ix] + worst[risk_idx], 2) <= floor[ix]
        delta = pnl[risk_idx]
        profit[ix] = np.round(profit[ix] + delta, 2)
        wins[ix] += delta >= PLAN.pay_win_thr
        floor[ix] = np.maximum(floor[ix], np.minimum(PLAN.fd.lock, np.round(profit[ix] - PLAN.fd.dd, 2)))
        amount = np.minimum(profit[ix] * PLAN.pay_frac, PLAN.pay_caps[0])
        ok = ~lost & (wins[ix] >= PLAN.pay_win_days) & (profit[ix] >= PLAN.pay_cycle_profit) & (amount >= PLAN.pay_min)
        status[rows[lost], cols[lost]] = -1
        done = (rows[ok], cols[ok])
        status[done] = 1
        # 计入从起点到最后交易日，周末自然日计入，申请/审核/银行等待不计。
        wait[done] = days[idx[rows[ok]]] - days[rows[ok]] + 1
        cash[done] = amount[ok] * PLAN.split[0][1]
    return status, wait, cash


def paired_interval(difference, block=42):
    """按起点顺序循环抽取连续块，保留重叠窗口的部分依赖，仅作差异稳定性诊断。"""
    rng = np.random.default_rng(20261218)
    n = len(difference)
    b = min(block, n)
    count = (n + b - 1) // b
    x = np.vstack((difference, difference[:b])).astype(float)
    prefix = np.vstack((np.zeros(x.shape[1]), x.cumsum(axis=0)))
    offsets = rng.integers(0, n, (1200, count))
    sums = (prefix[offsets + b] - prefix[offsets]).sum(axis=1)
    tail = count * b - n
    sums -= prefix[offsets[:, -1] + b] - prefix[offsets[:, -1] + b - tail]
    return np.percentile(sums / n * 100, [2.5, 97.5], axis=0)


def summarize(dates, result, scenario, name, size, horizon):
    status, wait, cash = result
    rows = []
    # 分段时限制窗口不能越过分段终点，近期单列查看稳定性。
    periods = [('2015–2019', '2015', '2020'), ('2020–2024', '2020', '2025'),
               ('2025起', '2025', '2027'), ('2020起', '2020', '2027'), ('全样本', '2015', '2027')]
    for period, begin, end in periods:
        mask = (dates[:len(status)] >= begin) & (dates[horizon - 1:] < end)
        if not mask.any():
            continue
        s, t, amounts = status[mask], wait[mask], cash[mask]
        paid = s == 1
        diff = paid.astype(float) - paid[:, [0]]
        if scenario == '基准' and horizon == 126:
            left, right = paired_interval(diff)
        else:
            left = right = np.full(len(POLICIES), np.nan)
        for j, (policy, cap) in enumerate(POLICIES):
            ok = paid[:, j]
            a = amounts[:, j]
            rows.append(dict(成交=scenario, 初始=name, 张数=size, 观察交易日=horizon, 行情=period,
                             模式=policy, 触发美元=cap, 起点数=len(s), 成功数=ok.sum(),
                             首提率=ok.mean(), 触线率=(s[:, j] == -1).mean(), 停用率=(s[:, j] == -2).mean(),
                             未决率=(s[:, j] == 0).mean(), 三十日内首提率=(ok & (t[:, j] <= 30)).mean(),
                             成功自然日中位=np.median(t[ok, j]) if ok.any() else np.nan,
                             成功平均分成=a[ok].mean() if ok.any() else np.nan, 全起点平均首笔=a.mean(),
                             较同仓无帽百分点=100 * diff[:, j].mean(), 差值下界=left[j], 差值上界=right[j]))
    return rows


def study(dates, signals):
    active = np.array([bool(trades) for _, trades in signals])
    records = []
    scenarios = {'基准': Execution(), '即时': Execution(delay=0), '延迟3分钟': Execution(delay=3),
                 '高滑点': Execution(slip=4), '低名义': Execution(notional=48000), '高名义': Execution(notional=60000)}
    for scenario, execution in scenarios.items():
        for size in (2, 1):
            daily = np.stack([replay_day(s, size, execution) for s in signals], axis=1)
            if scenario == '基准' and size == 2:
                # 条件检验只用起点前一天的信息，无论后续怎么做，上一日都是原来的 2 张无帽。
                big_win = np.r_[False, daily[0, :-1, 0] >= 1500] & (dates >= '2020')
            jobs = [('当前', CURRENT, 126)]
            if scenario == '基准':
                jobs += [('新户', NEW, 126), ('当前', CURRENT, 63), ('当前', CURRENT, 252)]
            for name, account, horizon in jobs:
                outcome = simulate(dates, active, daily, account, horizon)
                rows = summarize(dates, outcome, scenario, name, size, horizon)
                if scenario == '基准' and name == '当前' and horizon == 126:
                    status = outcome[0]
                    after = big_win[:len(status)]
                    for row in rows:
                        if row['行情'] != '2020起' or row['模式'] != '固定':
                            continue
                        j = CAPS.index(row['触发美元'])
                        row['前日赚1500起点数'] = int(after.sum())
                        row['其中首提数'] = int((status[after, j] == 1).sum())
                        row['达标交易日总数'] = int(((dates >= '2020') & (daily[0, :, j] >= PLAN.pay_win_thr)).sum())
                records.extend(rows)
        print(f'{scenario}完成', flush=True)
    return pd.DataFrame(records)


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DATA
    dates, signals = load_signals(path)
    print(f'数据 {path}，{dates[0].date()} 至 {dates[-1].date()}，共 {len(dates)} 个交易日', flush=True)
    table = study(dates, signals)
    REPORT.parent.mkdir(exist_ok=True)
    table.to_csv(REPORT.with_suffix('.csv'), index=False, float_format='%.6f', encoding='utf-8-sig')
    base = table.query("成交 == '基准' and 初始 == '当前' and 观察交易日 == 126 and 行情 == '2020起'")
    print(base.sort_values('首提率', ascending=False).groupby('张数').head(5).to_string(index=False))


if __name__ == '__main__':
    main()
