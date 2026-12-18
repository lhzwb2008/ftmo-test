"""离线验证 NT8 现金查询、账户选择和启动参数。不会加载真实 NT8 或发送指令。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import ninjatrader_client as nt

with patch("dotenv.load_dotenv"):
    import simulate_futures_core as core


class CashQueryTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(nt, "_cash_runtime", return_value=("powershell.exe", "test.dll")),
                  patch.dict(os.environ, NT8_ATI_PORT="36973"), patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)

    def test_batch_read_only_requested_positive_finite(self):
        name = "FNFT'Test$()"
        values = {name: 51779.22, "old": 0, "other": 50000, "bad": -1, "error": 123,
                  "nan": float("nan"), "inf": float("inf"), "flag": True, "text": "1"}
        reply = {"stage": "ok", "cash": values, "errors": {"error": "测试异常"}}
        accounts = [key for key in values if key != "other"]
        with patch.object(nt.subprocess, "run", return_value=Mock(returncode=0, stdout=json.dumps(reply))) as run:
            self.assertEqual(nt.query_nt8_cash_values(accounts + ["", name]), {name: 51779.22})
        args, kwargs = run.call_args
        self.assertNotIn(name, " ".join(args[0]))
        self.assertEqual(json.loads(kwargs["input"])["accounts"], accounts)
        self.assertEqual(kwargs["timeout"], 15)
        self.assertNotIn(".Command(", args[0][-1])

    def test_diagnostics(self):
        for stage, message in (("connect", "Server port"), ("load", "加载"), ("read", "CashValue")):
            with self.subTest(stage=stage), patch.object(nt.subprocess, "run", return_value=Mock(
                    returncode=0, stdout=json.dumps({"stage": stage, "error": "测试"}))):
                with self.assertRaisesRegex(nt.NinjaTraderError, message):
                    nt._managed_cash_values(["FNFTA"])
        with patch.object(nt.subprocess, "run", side_effect=subprocess.TimeoutExpired("测试", 15)):
            self.assertIsNone(nt.query_nt8_cash_values(["FNFTA"]))
        with patch.object(nt.subprocess, "run", return_value=Mock(returncode=0, stdout=b"bad")):
            self.assertIsNone(nt.query_nt8_cash_values(["FNFTA"]))

    def test_multiple_accounts_must_choose(self):
        names = ["FNFTCH", "FNFTFA", "FNFTOLD", "FNFTBUSY"]
        with patch.object(nt, "discover_nt8_accounts", return_value=names), \
                patch.object(nt, "_managed_cash_values", return_value={"FNFTCH": 50000, "FNFTFA": 51779.22, "FNFTBUSY": 60000}), \
                patch.object(nt, "_locked_by_other", side_effect=lambda name: 900 if name == "FNFTBUSY" else None), \
                patch.object(nt, "claim_nt8_account") as claim, patch("builtins.input", side_effect=["4", "2"]):
            self.assertEqual(nt.choose_nt8_account("FNFT"), "FNFTFA")
            claim.assert_called_once_with("FNFTFA")

    def test_single_free_account(self):
        with patch.object(nt, "discover_nt8_accounts", return_value=["FNFTA", "FNFTB"]), \
                patch.object(nt, "_managed_cash_values", return_value={"FNFTB": 50000}), \
                patch.object(nt, "_locked_by_other", return_value=None), patch.object(nt, "claim_nt8_account") as claim:
            self.assertEqual(nt.choose_nt8_account("FNFT"), "FNFTB")
            claim.assert_called_once_with("FNFTB")

    def test_directory_is_not_order_confirmation(self):
        messages = []
        with tempfile.TemporaryDirectory() as tmp:
            nt.create_client_or_none("FNFTTEST", "MNQ 03-27", tmp, logger_print=messages.append)
            self.assertIn("未验证下单或成交", messages[0])
            self.assertFalse(os.listdir(tmp))


class FundingTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.dict(vars(core), ACTIVE_PROGRAM=core.FUNDEDNEXT_FLEX, NT8_ACCOUNT="FNFTFA", print=Mock()),
                  patch.dict(os.environ, NT8_SIZE="50K", NT8_BALANCE="")):
            p.start()
            self.addCleanup(p.stop)

    def test_read_funded_after_menu_and_retry(self):
        with patch.object(core, "read_nt8_cash_value", side_effect=[None, 51779.22]) as read, \
                patch("builtins.input", side_effect=["3", ""]):
            core.prompt_capital_settings()
            self.assertEqual(read.call_count, 2)
            read.assert_called_with("FNFTFA")
        self.assertEqual(core.INITIAL_CAPITAL, 51779.22)
        self.assertEqual(core.EOD_HIGH_WATER, 51600)
        self.assertEqual(core.calculate_contract_qty(), 2)
        self.assertEqual(core.MAX_DAILY_PROFIT_AMOUNT, 250)
        self.assertEqual(core.MAX_PROFIT_AMOUNT, -1)

    def test_no_default_or_nonfinite_input(self):
        with patch.object(core, "read_nt8_cash_value", return_value=None), \
                patch("builtins.input", side_effect=["1", "nan", "0", "-1", "inf", "$50,250.00"]):
            core.prompt_capital_settings()
        self.assertEqual(core.INITIAL_CAPITAL, 50250)
        self.assertEqual(core.MAX_PROFIT_AMOUNT, 2500)
        with patch.object(core, "read_nt8_cash_value", return_value=None), \
                patch("builtins.input", side_effect=["3", EOFError]), self.assertRaises(SystemExit):
            core.prompt_capital_settings()


class WindowsRuntimeTests(unittest.TestCase):
    def test_windows_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            dll = Path(folder) / "NinjaTrader 8" / "bin" / "NinjaTrader.Client.dll"
            dll.parent.mkdir(parents=True)
            dll.touch()
            for size, system in ((2**63 - 1, "System32"), (2**31 - 1, "Sysnative")):
                shell = Path(folder) / system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
                shell.parent.mkdir(parents=True)
                shell.touch()
                with patch.object(nt.platform, "system", return_value="Windows"), patch.object(nt.sys, "maxsize", size), \
                        patch.dict(os.environ, SystemRoot=folder, ProgramW6432=folder, NT8_CLIENT_DLL=""):
                    self.assertEqual(nt._cash_runtime(), (str(shell), str(dll)))


# 用独立临时程序集验证实际 PowerShell 调用和 JSON 编解码，测试类没有交易接口。
_FAKE_DLL = """
namespace NinjaTrader.Client {
    public class Client {
        private int reads;
        private int attempts;
        private int port = 36973;
        public int SetUp(string host, int p) { port = p; return host == "localhost" ? 0 : -1; }
        public int Connected(int show) { return show == 0 && port != 12345 && attempts++ > 0 ? 0 : -1; }
        public double CashValue(string name) {
            if (name == "BAD") throw new System.Exception("bad");
            if (name == "OLD") return 0;
            if (name == "LATE" && reads++ == 0) return 0;
            return 51779.22;
        }
        public int TearDown() { return 0; }
    }
}
"""


class ManagedClientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("powershell.exe") or shutil.which("pwsh"), "本机没有 PowerShell")
    def test_dotnet_bridge(self):
        shell = shutil.which("powershell.exe") or shutil.which("pwsh")
        with tempfile.TemporaryDirectory() as folder:
            dll = str(Path(folder).resolve() / "模拟 NT8.dll")
            command = "$ErrorActionPreference='Stop'; Add-Type -TypeDefinition ([Console]::In.ReadToEnd()) -OutputAssembly $env:FAKE_NT8_DLL"
            subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                           input=_FAKE_DLL.encode("ascii"), env=dict(os.environ, FAKE_NT8_DLL=dll), check=True, timeout=30)
            with patch.object(nt, "_cash_runtime", return_value=(shell, dll)), \
                    patch.dict(os.environ, NT8_ATI_PORT="36973"), patch("builtins.print"):
                names = ["BAD", "OLD", "LATE", "FNFTFA"]
                self.assertEqual(nt._managed_cash_values(names), {"LATE": 51779.22, "FNFTFA": 51779.22})
                with patch.dict(vars(core), ACTIVE_PROGRAM=core.FUNDEDNEXT_FLEX, NT8_ACCOUNT="FNFTFA"), \
                        patch.dict(os.environ, NT8_SIZE="50K", NT8_BALANCE=""), patch("builtins.input", side_effect=["3"]):
                    core.prompt_capital_settings()
                    self.assertEqual((core.INITIAL_CAPITAL, core.MAX_DAILY_PROFIT_AMOUNT), (51779.22, 250))
                os.environ["NT8_ATI_PORT"] = "12345"
                with self.assertRaisesRegex(nt.NinjaTraderError, "12345"):
                    nt._managed_cash_values(["FNFTFA"])


if __name__ == "__main__":
    unittest.main()
