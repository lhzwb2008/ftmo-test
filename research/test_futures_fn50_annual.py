"""Flex 50K 年度现金流的离线边界测试。金额输入为美元，账本为美分。"""

import unittest

import numpy as np

import futures_fn50_annual as annual


def paths(changes):
    pnl = np.repeat(np.rint(np.array(changes)[:, None] * 100).astype(int), len(annual.CHOICES), axis=1)
    return np.stack((pnl, np.minimum(0, pnl)))


def replay(changes, existing=False, policies=None, **options):
    days = np.arange(len(changes))
    traded = np.ones(len(changes), bool)
    return annual.funded(days, traded, paths(changes), existing, policies or [annual.Policy('基准', (2, 0))], **options)


class AnnualTest(unittest.TestCase):
    def test_first_day_already_counted(self):
        result = replay([200] * 4, existing=True)
        self.assertEqual(result.when[0, 0, 0], 3)
        self.assertEqual(result.cash[0, 0, 0], 122513)
        self.assertEqual(replay([200] * 4).cash.sum(), 0)

    def test_first_withdrawal_locks_floor(self):
        # 首笔后留存 500，亏损 400 正好触及 100。少亏一分仍然有效。
        self.assertEqual(replay([200] * 5 + [-400, 900]).end[0, 0], 6)
        self.assertEqual(replay([200] * 5 + [-399.99, 900]).end[0, 0], 7)

    def test_each_cycle_needs_five_days_and_500(self):
        # 第一轮后账户留存足够，但本轮 499.99 还不能申请。
        result = replay([600] * 5 + [-500.01] + [200] * 5 + [.01])
        self.assertEqual(result.when[0, 0, 1], 11)
        self.assertEqual(result.cash[0, 0, 1], 95000)

    def test_withdrawal_base_and_pause(self):
        result = replay([200] * 11, pause=1)
        self.assertEqual(result.when[0, 0, :2].tolist(), [4, 10])
        self.assertEqual(result.cash[0, 0, :2].tolist(), [47500, 71250])
        result = replay([200] * 10, cycle_only=True)
        self.assertEqual(result.cash[0, 0, :2].tolist(), [47500, 47500])

    def test_limit_only_for_first_existing_payout(self):
        policy = [annual.Policy('小额首提', (2, 0), request=500)]
        self.assertEqual(replay([600] * 10, True, policy).cash[0, 0, :2].tolist(), [47500, 142500])
        self.assertEqual(replay([600] * 10, False, policy).cash[0, 0, 0], 142500)

    def test_fifth_reward_ends_account(self):
        result = replay([600] * 35)
        self.assertEqual(result.end[0, 0], 25)
        self.assertEqual(result.cash[0, 0].sum(), 712500)

    def test_challenge_consistency_and_floor(self):
        def check(changes):
            n = len(changes)
            signals = [(1, [True])] * n
            end, passed = annual.challenge(signals, np.arange(n), paths(changes), annual.fn.Execution())
            return end[0], bool(passed[0])

        self.assertEqual(check([900, 900, 900]), (3, True))
        self.assertEqual(check([1050, 750, 700]), (3, False))
        self.assertEqual(check([500, -1500, 900]), (2, False))

    def test_failed_evaluation_repurchase_and_deadline(self):
        # 首日触线，第二天重考失败，第三天再买并通过，之后第 5 日可首提。
        changes = [-1700] + [600] * 8
        current = replay(changes, existing=True)
        fresh = replay(changes)
        evaluation = (np.arange(1, 10), np.arange(9) >= 2)
        for horizon, amount in ((7, 0), (8, 142500)):
            result = annual.portfolio(current, fresh, evaluation, horizon=horizon)
            self.assertEqual([a[0, 0] for a in result], [0, 0, amount, int(amount > 0), 2])

    def test_stop_at_live_review(self):
        changes = [600] * 120
        evals = (np.arange(1, 121), np.ones(120, bool))
        result = annual.portfolio(replay(changes, existing=True), replay(changes), evals, horizon=120)
        self.assertEqual([a[0, 0] for a in result], [712500, 5, 2137500, 15, 2])


if __name__ == '__main__':
    unittest.main()
