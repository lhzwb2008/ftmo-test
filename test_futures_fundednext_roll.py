"""FundedNext 换月和日盈帽离线测试。不连接行情、NT8 或交易数据库，不写真实 OIF。"""
import sys
import unittest
from datetime import date, datetime
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from ninjatrader_client import NinjaTraderClient, NinjaTraderError

with patch("dotenv.load_dotenv"):
    import simulate_futures_core as core


class FundedNextRollTest(unittest.TestCase):
    def test_quarter_boundaries(self):
        for day, expected in (
            ("2026-09-09", "MNQ 09-26"),
            ("2026-09-10", "MNQ 12-26"),
            ("2026-12-09", "MNQ 12-26"),
            ("2026-12-10", "MNQ 03-27"),
            ("2026-12-18", "MNQ 03-27"),
            ("2027-01-01", "MNQ 03-27"),
            ("2027-03-10", "MNQ 03-27"),
            ("2027-03-11", "MNQ 06-27"),
            ("2027-06-08", "MNQ 06-27"),
            ("2027-06-09", "MNQ 09-27"),
        ):
            with self.subTest(day=day):
                self.assertEqual(core.nt8_instrument_for_date(core.FUNDEDNEXT_FLEX, date.fromisoformat(day)), expected)

    def test_holiday_expiries(self):
        self.assertEqual(core.mnq_quarterly_expiry(2008, 3), date(2008, 3, 20))
        self.assertEqual(core.mnq_quarterly_expiry(2026, 6), date(2026, 6, 18))
        self.assertEqual(core.mnq_quarterly_expiry(2027, 6), date(2027, 6, 17))
        self.assertEqual(core.mnq_quarterly_expiry(2028, 6), date(2028, 6, 16))

    def test_lucid_still_manual(self):
        for program in (core.LUCID_FLEX, core.LUCID_FLEX_DLL):
            self.assertEqual(core.nt8_instrument_for_date(program, date(2027, 3, 19)), core.NT8_INSTRUMENT)


class FundedNextCapTest(unittest.TestCase):
    def setUp(self):
        self.enter_patch(patch.dict(vars(core), print=Mock(), ACTIVE_PROGRAM=core.FUNDEDNEXT_FLEX))
        self.enter_patch(patch.dict(core.os.environ, NT8_BALANCE="51779.22", NT8_SIZE="50K"))

    def enter_patch(self, item):
        item.start()
        self.addCleanup(item.stop)

    def test_menu_keeps_existing_choices_and_two_contracts(self):
        for choice, cap in (("3", 250), ("4", 1500), ("2", -1), ("1", 900)):
            with self.subTest(choice=choice), patch("builtins.input", return_value=choice):
                core.prompt_capital_settings()
                self.assertEqual(core.MAX_DAILY_PROFIT_AMOUNT, cap)
                self.assertEqual(core.phase_contracts(), 2)
                self.assertEqual(core.CURRENT_PHASE, "1" if choice == "1" else "funded")
                self.assertEqual(core.MAX_PROFIT_AMOUNT > 0, choice == "1")

    def test_other_accounts_cannot_select_funded_caps(self):
        for program, size in ((core.LUCID_FLEX, "50K"), (core.FUNDEDNEXT_FLEX, "100K"), (core.FUNDEDNEXT_FLEX, "150K")):
            with patch.dict(core.os.environ, NT8_SIZE=size), patch("builtins.input", side_effect=["3", "4", "2"]) as prompt:
                core.ACTIVE_PROGRAM = program
                core.prompt_capital_settings()
                self.assertEqual(prompt.call_count, 3)
                self.assertEqual(core.MAX_DAILY_PROFIT_AMOUNT, -1)

    def test_estimated_realized_plus_open_profit(self):
        core.get_us_eastern_time = Mock(return_value=datetime(2026, 12, 18, 10))
        core.get_quote = Mock(return_value={"last_done": 651})
        core.NQ_QQQ_RATIO = 40
        core.DAILY_PNL = 90
        core.TOTAL_PNL = 3000
        core.time_module = Mock()
        core.time_module.sleep.side_effect = lambda _: setattr(core, "DAILY_LOSS_MONITOR_ACTIVE", False)
        for choice, expected in (("2", False), ("4", False), ("3", True)):
            with patch("builtins.input", return_value=choice):
                core.prompt_capital_settings()
            core.DAILY_LOSS_MONITOR_ACTIVE = True
            core.FORCE_CLOSE_POSITION = core.DAILY_PROFIT_CAP_TRIGGERED = False
            core.daily_loss_monitor_thread(core.SYMBOL, {"quantity": 2, "entry_price": 650})
            self.assertEqual(core.FORCE_CLOSE_POSITION, expected)
            self.assertEqual(core.DAILY_PROFIT_CAP_TRIGGERED, expected)
            self.assertFalse(core.PROFIT_TARGET_TRIGGERED)


class OfflineOrderTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.client = NinjaTraderClient("FNFT_TEST", "MNQ 12-26", incoming_dir=folder.name)
        self.client._write_oif = Mock(return_value="test.txt")
        self.patches = patch.multiple(
            core, NT8_CLIENT=self.client, ACTIVE_PROGRAM=core.FUNDEDNEXT_FLEX,
            get_us_eastern_time=Mock(return_value=datetime(2026, 12, 18, 9, 40)),
            write_signal_to_sqlite=Mock(return_value=1), print=Mock(), create=True,
        )
        self.patches.start()
        self.addCleanup(self.patches.stop)

    def test_startup_passes_selected_month_to_client(self):
        factory = Mock(return_value=None)
        with patch.multiple(sys, stdout=sys.stdout, stderr=sys.stderr), patch.multiple(
            core, prompt_instance_identity=Mock(), prompt_capital_settings=Mock(),
            ACCOUNT_START_BALANCE=50_000, INITIAL_CAPITAL=50_000, ACTIVE_RULE=core.ACTIVE_RULE,
            Logger=Mock(), ensure_market_data_service_available=Mock(return_value=True),
            init_sqlite_database=Mock(), create_client_or_none=factory, run_trading_strategy=Mock(),
        ):
            core.run_application(core.FUNDEDNEXT_FLEX)
        self.assertEqual(factory.call_args.args[1], "MNQ 03-27")

    def test_long_running_instance_rechecks_on_next_trading_day(self):
        # 两个盘前时点，无行情、无监控线程。模拟时钟用完即停止循环。
        before = datetime(2026, 12, 9, 8)
        after = datetime(2026, 12, 10, 8)
        core.get_us_eastern_time.side_effect = [before, before, after]
        with patch.multiple(
            core, time_module=Mock(), is_trading_day=Mock(return_value=(True, False)),
            DAILY_PNL_HISTORY={}, DAILY_TRADES=[], DAILY_PNL=0.0, LAST_STATS_DATE=None,
            INITIAL_CAPITAL=50_000, ACCOUNT_START_BALANCE=50_000, EOD_HIGH_WATER=50_000,
        ), self.assertRaises(StopIteration):
            core.run_trading_strategy()
        self.assertEqual(self.client.instrument, "MNQ 03-27")
        self.client._write_oif.assert_not_called()

    def test_close_uses_old_month_until_flat(self):
        day = date(2026, 12, 18)
        for qty in (2, -2):
            core.refresh_nt8_contract(day, qty)
            self.assertEqual(self.client.instrument, "MNQ 12-26")
        core.submit_order(core.SYMBOL, "Sell", 0, is_close=True)
        core.refresh_nt8_contract(day, 0)
        core.submit_order(core.SYMBOL, "Buy", 2)
        close, entry = self.client._write_oif.call_args_list
        self.assertTrue(close.args[0][0].startswith("CLOSEPOSITION;FNFT_TEST;MNQ 12-26;"))
        self.assertTrue(entry.args[0][0].startswith("PLACE;FNFT_TEST;MNQ 03-27;BUY;2;"))

    def test_retry_stays_on_old_month(self):
        self.client._write_oif.side_effect = [NinjaTraderError("写入失败"), "retry.txt"]
        self.assertEqual(core.submit_order(core.SYMBOL, "Sell", 0, is_close=True), "retry.txt")
        first, retry = self.client._write_oif.call_args_list
        self.assertEqual(first, retry)
        self.assertIn("MNQ 12-26", retry.args[0][0])

    def test_write_errors_do_not_advance_position(self):
        self.client._write_oif.side_effect = NinjaTraderError("写入失败")
        for closing, attempts in ((True, 2), (False, 1)):
            with self.subTest(closing=closing):
                self.client._write_oif.reset_mock()
                with self.assertRaisesRegex(NinjaTraderError, "停止本实例"):
                    core.submit_order(core.SYMBOL, "Sell", 2, is_close=closing)
                self.assertEqual(self.client._write_oif.call_count, attempts)

    def test_lucid_preserves_contract_and_error_handling(self):
        self.client._write_oif.side_effect = NinjaTraderError("写入失败")
        with patch.object(core, "ACTIVE_PROGRAM", core.LUCID_FLEX):
            core.refresh_nt8_contract(date(2026, 12, 18), 0)
            self.assertEqual(self.client.instrument, "MNQ 12-26")
            self.assertEqual(core.submit_order(core.SYMBOL, "Sell", 0, is_close=True), "ATI_ERROR")


if __name__ == "__main__":
    unittest.main()
