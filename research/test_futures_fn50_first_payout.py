"""离线校验，运行 python3 research/test_futures_fn50_first_payout.py。"""

import unittest

import numpy as np
import pandas as pd

import futures_fn50_first_payout as fn


def one_path(changes, lows=None, account=fn.CURRENT, dates=None):
    n = len(changes)
    if dates is None:
        dates = pd.date_range('2020-01-01', periods=n)
    pnl = np.array(changes, dtype=float)[:, None]
    worst = np.minimum(pnl, 0) if lows is None else np.array(lows)[:, None]
    result = fn.simulate(dates, pnl[:, 0] != 0, (pnl, worst), account, n, [('固定', 0)])
    return tuple(a.item() for a in result)


class TestFirstPayout(unittest.TestCase):
    def test_five_separate_days(self):
        self.assertEqual(one_path([1800, 199.99, 200, 200])[0], 0)
        self.assertEqual(one_path([1800, 199.99, 200, 200, 200]), (1, 5, 1425))
        self.assertAlmostEqual(one_path([200] * 4)[2], (1779.22 + 800) * .5 * .95)

    def test_touch_before_recovery(self):
        self.assertEqual(one_path([200] * 4, [0, 0, 0, -2279.22])[0], -1)
        self.assertEqual(one_path([200] * 4, [0, 0, 0, -2279.21])[0], 1)
        self.assertEqual(one_path([800, 200], [0, -1500], fn.NEW)[0], -1)
        self.assertEqual(one_path([2200, 200], [0, -1600], fn.NEW)[0], 0)

    def test_need_both_profit_and_days(self):
        self.assertEqual(one_path([-501] + [200] * 5, account=fn.NEW)[0], 0)
        self.assertEqual(one_path([-501] + [200] * 5 + [1], account=fn.NEW), (1, 7, 237.5))

    def test_inactivity(self):
        for gap, expected in ((30, 0), (31, -2)):
            self.assertEqual(one_path([1, 1], dates=pd.date_range('2020-01-01', periods=2, freq=f'{gap}D'))[0], expected)

    def test_trigger_cost_delay_and_stop(self):
        # 冷清日 2 张变 1 张，毛利到 250 后再等一分钟，计入那一分钟低点并停掉下一笔。
        trade = (np.array([.25, .20, .40]), np.array([.10, -.05, .10]))
        pnl, low = fn.replay_day((.5, [trade, trade]), 2, fn.Execution(notional=1000), caps=(0, 250))
        np.testing.assert_allclose(pnl, [800 - 7.76, 200 - 3.88])
        np.testing.assert_allclose(low, [-51.94, -51.94])

    def test_multiple_trades_cumulative(self):
        trade = (np.array([.13, .15]), np.array([.10, .10]))
        pnl, _ = fn.replay_day((1., [trade] * 3), 1, fn.Execution(notional=1000, delay=0), caps=(0, 250))
        np.testing.assert_allclose(pnl, [450 - 11.64, 280 - 7.76])


if __name__ == '__main__':
    unittest.main()
