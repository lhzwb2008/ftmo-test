# -*- coding: utf-8 -*-
"""
NinjaTrader 8 ATI (Automated Trading Interface) 文件接口客户端
用于 FundedNext Futures 等期货 prop 账户的自动下单。

原理: 把一行 ATI 指令写成 oif*.txt 丢进 NT8 监听的 incoming 文件夹,
NT8 会立即读取执行（与 CFD 方案中 "SQLite + MT5 EA" 相同的落地文件架构）。

Windows 服务器上的准备工作:
    1. 安装 NinjaTrader 8, 用 FundedNext 提供的凭据登录（连接到对应的 prop 连接）
    2. Tools → Options → Automated trading interface → 勾选 "AT Interface" 启用 ATI
    3. NT8 与本脚本跑在同一台 Windows 机器上

账户/合约配置由各 simulate_*.py 在启动时传入（一台机器可多开多个进程, 各管各的账户）:
    account       NT8 里的账户名（Accounts 标签页 Name 列, 非 Display Name）
    instrument    NT8 格式的合约名（含到期月，FundedNext 自动选月）
    incoming_dir  可选: incoming 文件夹路径, 默认 ~/Documents/NinjaTrader 8/incoming（同机所有程序共用同一目录）
    file_tag      可选: 写入 OIF 文件名的短标签, 多进程并行时避免文件名碰撞

ATI 指令格式（分号分隔, 可选字段留空但保留分号）:
    PLACE;<账户>;<合约>;<BUY|SELL>;<手数>;MARKET;0;0;DAY;;;;
    CLOSEPOSITION;<账户>;<合约>;;;;;;;;;;
    FLATTENEVERYTHING;;;;;;;;;;;;   # 危险: 平掉该 NT8 下全部账户; 多账户场景请勿使用
"""
import json
import math
import os
import platform
import re
import subprocess
import sys
import time


class NinjaTraderError(Exception):
    pass


def default_incoming_dir():
    if platform.system() == "Windows":
        docs = os.path.join(os.path.expanduser("~"), "Documents")
        return os.path.join(docs, "NinjaTrader 8", "incoming")
    # 非 Windows 仅用于本地测试
    return os.path.join(".", "nt8_incoming")


def sanitize_file_tag(tag):
    """OIF 文件名只保留安全字符, 避免路径/空格问题。"""
    if not tag:
        return "nt8"
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(tag).strip())
    return cleaned[:48] or "nt8"


class NinjaTraderClient:
    def __init__(self, account, instrument, incoming_dir=None, file_tag=None):
        self.account = account
        self.instrument = instrument
        self.incoming_dir = incoming_dir or default_incoming_dir()
        self.file_tag = sanitize_file_tag(file_tag or account)

        missing = [k for k, v in {
            "account": self.account,
            "instrument": self.instrument,
        }.items() if not v]
        if missing:
            raise NinjaTraderError(f"缺少配置: {', '.join(missing)}（请在启动参数或脚本中填写）")

        if not os.path.isdir(self.incoming_dir):
            raise NinjaTraderError(
                f"NT8 incoming 文件夹不存在: {os.path.abspath(self.incoming_dir)}\n"
                "请确认 NinjaTrader 8 已安装且已启用 ATI (Tools → Options → Automated trading interface), "
                "或通过 NT8_INCOMING_DIR 指定正确路径"
            )

    MAX_WRITE_RETRIES = 6

    def _write_oif(self, lines):
        """直接写 .txt 到 incoming 目录。
        ⚠️ 不能用 tmp+rename 的原子写法: NT8 ATI 监听的是文件"创建"事件——
        改名不触发处理(指令被无视), 而 .tmp 落盘会被 NT8 立刻抢占报 Unknown OIF file type
        并锁住文件导致改名 WinError 5(2026-07-08 实盘已踩坑)。
        指令只有一行, 单次 write+close 足够快, 半截文件风险可忽略。
        失败(目录被杀毒软件等瞬时锁定)则指数退避重试, 每次换新文件名。
        文件名含 file_tag, 多进程并行时避免碰撞。"""
        last_err = None
        for attempt in range(self.MAX_WRITE_RETRIES):
            fname = f"oif_{self.file_tag}_{int(time.time() * 1000)}_{attempt}"
            final_path = os.path.join(self.incoming_dir, fname + ".txt")
            try:
                with open(final_path, "w", encoding="ascii", newline="\r\n") as f:
                    for line in lines:
                        f.write(line + "\n")
                return final_path
            except OSError as e:
                last_err = e
                time.sleep(0.5 * (attempt + 1))
        raise NinjaTraderError(f"OIF 写入重试 {self.MAX_WRITE_RETRIES} 次后仍失败: {last_err}")

    def place_market_order(self, action, qty):
        """市价单。action: 'Buy'/'Sell', qty: 手数(正整数)。返回 OIF 文件名作为订单标识。"""
        if qty <= 0:
            raise NinjaTraderError(f"下单手数必须为正: {qty}")
        act = "BUY" if action.lower() == "buy" else "SELL"
        line = f"PLACE;{self.account};{self.instrument};{act};{int(qty)};MARKET;0;0;DAY;;;;"
        path = self._write_oif([line])
        return os.path.basename(path)

    def close_all(self):
        """平掉该合约在该账户的全部持仓（NT8 CLOSEPOSITION 指令, 无持仓时 NT8 自行忽略）。
        返回 (OIF 文件名, None)。文件接口无法查询持仓数量, 手数由 NT8 端决定。"""
        line = f"CLOSEPOSITION;{self.account};{self.instrument};;;;;;;;;;"
        path = self._write_oif([line])
        return os.path.basename(path), None

    def flatten_everything(self):
        """紧急指令: 平掉该 NT8 客户端下所有账户所有持仓并撤销全部挂单。
        ⚠️ 多账户并行时严禁调用——会误伤其他进程管理的账户。"""
        path = self._write_oif(["FLATTENEVERYTHING;;;;;;;;;;;;"])
        return os.path.basename(path)


def nt8_data_dir():
    """NinjaTrader 8 用户目录。中文 Windows 的“文档”实际路径仍是 Documents。"""
    home = os.path.expanduser("~")
    for rel in (
        ("Documents", "NinjaTrader 8"),
        ("OneDrive", "Documents", "NinjaTrader 8"),
        ("My Documents", "NinjaTrader 8"),
    ):
        path = os.path.join(home, *rel)
        if os.path.isdir(path):
            return path
    return os.path.join(home, "Documents", "NinjaTrader 8")


def _scan_bytes_for_accounts(data, prefix):
    """从文本或 UTF-16 字节里抽出以 prefix 开头的账户名。"""
    prefix = prefix.upper()
    found = []
    for encoding, step in (("ascii", 1), ("utf-16le", 2)):
        needle = prefix.encode(encoding)
        start = 0
        while True:
            index = data.find(needle, start)
            if index < 0:
                break
            chars = [prefix]
            pos = index + len(needle)
            while pos + step <= len(data):
                chunk = data[pos:pos + step]
                if encoding == "utf-16le" and chunk[1] != 0:
                    break
                char = chr(chunk[0])
                if not char.isalnum():
                    break
                chars.append(char.upper())
                pos += step
            name = "".join(chars)
            if len(name) > len(prefix):
                found.append(name)
            start = index + max(len(needle), 1)
    return found


def discover_nt8_accounts(prefix, max_age_hours=36, root=None):
    """读 NinjaTrader 最近的 log/trace/outgoing，找出出现过的账户名。

    ATI 文件接口不能列举账户。账户一连上，名字会出现在当天日志里。
    只看最近 max_age_hours 内改过的文件。正在追加的日志和 outgoing 里的旧指令
    仍会带上已经断开的账户，所以这里的结果还不是“当前在线”。
    数据库里有全部历史账户，故意不扫。由 query_nt8_cash_values 再筛选可读取现金的候选。
    """
    if not prefix:
        return []
    root = root or nt8_data_dir()
    cutoff = time.time() - max_age_hours * 3600
    paths = []
    for folder in ("log", "trace", "outgoing"):
        directory = os.path.join(root, folder)
        if not os.path.isdir(directory):
            continue
        for name in os.listdir(directory):
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                continue
            try:
                if os.path.getmtime(path) >= cutoff and os.path.getsize(path) <= 80 * 1024 * 1024:
                    paths.append(path)
            except OSError:
                continue
    found = []
    seen = set()
    for path in sorted(paths, key=lambda item: os.path.getmtime(item), reverse=True):
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as handle:
                if size > 4 * 1024 * 1024:
                    handle.seek(size - 4 * 1024 * 1024)
                data = handle.read()
        except OSError:
            continue
        for account in _scan_bytes_for_accounts(data, prefix):
            if account not in seen:
                seen.add(account)
                found.append(account)
    return sorted(found)


def _process_alive(pid):
    if pid <= 0:
        return False
    if platform.system() == "Windows":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _account_lock_path(account):
    os.makedirs("logs", exist_ok=True)
    return os.path.join("logs", "nt8_%s.pid" % sanitize_file_tag(account))


def _locked_by_other(account):
    path = _account_lock_path(account)
    if not os.path.exists(path):
        return None
    try:
        pid = int(open(path, encoding="ascii").read().strip())
    except (OSError, ValueError):
        return None
    if pid == os.getpid() or not _process_alive(pid):
        return None
    return pid


def claim_nt8_account(account):
    """占住这个账户，避免同一台机器上两个进程下同一个账户。进程退出时释放。"""
    import atexit
    path = _account_lock_path(account)
    fd = None
    for _ in range(2):
        other = _locked_by_other(account)
        if other:
            raise NinjaTraderError("账户 %s 已有程序在跑（pid %s）" % (account, other))
        try:
            os.remove(path)
        except OSError:
            pass
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            fd = None
    if fd is None:
        raise NinjaTraderError("账户 %s 刚被另一个窗口领走，请再启动一次" % account)
    os.write(fd, str(os.getpid()).encode("ascii"))
    os.close(fd)

    def _release():
        try:
            if int(open(path, encoding="ascii").read().strip()) == os.getpid():
                os.remove(path)
        except (OSError, ValueError):
            pass

    atexit.register(_release)
    return path


# NinjaTrader.Client.dll 是 .NET Framework 程序集。在 64 位 Windows PowerShell
# 中只读查询，避免在策略进程加载 CLR。脚本固定，路径和账号仅通过标准输入传递。
_CASH_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$client = $null
$result = @{stage='load'; cash=@{}; errors=@{}}
try {
    $request = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
    [void][Reflection.Assembly]::LoadFrom($request.dll)
    $client = [NinjaTrader.Client.Client]::new()
    $result.stage = 'connect'
    if ($request.port -ne 36973 -and $client.SetUp('localhost', [int]$request.port) -ne 0) {
        throw 'SetUp'
    }
    for ($i = 0; $i -lt 3; $i++) {
        if ($i -gt 0) { Start-Sleep -Milliseconds 350 }
        if ($client.Connected(0) -eq 0) { $result.stage = 'read'; break }
    }
    if ($result.stage -eq 'read') {
        foreach ($name in $request.accounts) {
            try {
                $value = $client.CashValue([string]$name)
                if ($value -eq 0) {
                    Start-Sleep -Milliseconds 200
                    $value = $client.CashValue([string]$name)
                }
                $result.cash[$name] = $value
            } catch {
                $result.errors[$name] = $_.Exception.GetBaseException().Message
            }
        }
        $result.stage = 'ok'
    }
} catch {
    $result.error = $_.Exception.GetBaseException().Message
} finally {
    if ($null -ne $client) {
        try { [void]$client.TearDown() } catch { $result.teardown = $_.Exception.Message }
    }
}
[Console]::WriteLine((ConvertTo-Json -InputObject $result -Depth 4 -Compress))
"""


def _cash_runtime():
    if platform.system() != "Windows":
        raise NinjaTraderError("NT8 余额查询须在运行 NinjaTrader 的 Windows 上执行")
    # 32 位 Python 通过 Sysnative 启动系统自带的 64 位 Windows PowerShell。
    root = os.environ.get("SystemRoot", r"C:\Windows")
    system = "Sysnative" if sys.maxsize <= 2**32 else "System32"
    powershell = os.path.join(root, system, "WindowsPowerShell", "v1.0", "powershell.exe")
    if not os.path.isfile(powershell):
        raise NinjaTraderError(f"找不到 Windows PowerShell，检查 {powershell}")
    override = os.environ.get("NT8_CLIENT_DLL", "").strip()
    folders = (os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
               r"C:\Program Files", r"C:\Program Files (x86)")
    paths = [override] if override else [os.path.join(p, "NinjaTrader 8", "bin", "NinjaTrader.Client.dll") for p in folders if p]
    dll = next((p for p in paths if os.path.isabs(p) and os.path.isfile(p)), None)
    if dll is None:
        raise NinjaTraderError("找不到 NinjaTrader.Client.dll，请检查安装目录或设置 NT8_CLIENT_DLL 为 DLL 绝对路径")
    return powershell, dll


def _managed_cash_values(accounts):
    powershell, dll = _cash_runtime()
    port = os.environ.get("NT8_ATI_PORT", "36973").strip()
    if not re.fullmatch(r"\d{1,5}", port) or not 1 <= int(port) <= 65535:
        raise NinjaTraderError("NT8_ATI_PORT 必须为 1 到 65535 之间的端口号")
    payload = json.dumps({"dll": dll, "port": int(port), "accounts": accounts}, ensure_ascii=True)
    try:
        process = subprocess.run(
            [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _CASH_SCRIPT],
            input=payload.encode("ascii"), capture_output=True, timeout=15,
        )
    except subprocess.TimeoutExpired as exc:
        raise NinjaTraderError("查询 NT8 现金超时（15 秒），请检查 NinjaTrader 和 ATI") from exc
    except OSError as exc:
        raise NinjaTraderError(f"无法启动 Windows PowerShell，{exc}") from exc
    if process.returncode:
        detail = process.stderr.decode("utf-8", errors="replace").strip()[:300]
        raise NinjaTraderError(f"PowerShell 退出码 {process.returncode}，{detail}")
    try:
        result = json.loads(process.stdout)
    except ValueError as exc:
        raise NinjaTraderError("NT8 客户端没有返回有效的余额查询结果") from exc
    if not isinstance(result, dict):
        raise NinjaTraderError("NT8 余额查询返回格式异常")
    if result.get("teardown"):
        print(f"⚠️ NT8 查询结束时释放客户端失败，{result['teardown']}")
    stage = result.get("stage")
    detail = result.get("error", "")
    if stage == "load":
        raise NinjaTraderError(f"无法加载 NT8 .NET 客户端 {dll}，{detail}")
    if stage == "connect":
        raise NinjaTraderError(f"无法连接本机 ATI，请检查 NinjaTrader、AT Interface 开关和 Server port {port}。{detail}")
    if stage != "ok" or not isinstance(result.get("cash"), dict) or not isinstance(result.get("errors"), dict):
        raise NinjaTraderError(f"NT8 CashValue 查询失败。{detail}")
    found = {}
    for account in accounts:
        if account in result["errors"]:
            print(f"⚠️ NT8 读取 {account} 的 Cash Value 失败，{result['errors'][account]}")
            continue
        value = result["cash"].get(account)
        if type(value) in (int, float) and 0 < value < sys.float_info.max and math.isfinite(value):
            found[account] = float(value)
    return found


def query_nt8_cash_values(accounts):
    """读这些账户的 Cash Value。

    返回 None 表示查询不可用，返回字典时仅包含现金有效且大于零的账户。
    部分连接不支持 CashValue，不能仅凭零值判断账户已断线。
    """
    names = list(dict.fromkeys(name for name in accounts if name))
    if not names:
        return {}
    try:
        return _managed_cash_values(names)
    except NinjaTraderError as exc:
        print(f"⚠️ NT8 余额查询不可用，{exc}")
        return None


def split_live_accounts(found, cash):
    """cash 来自 query_nt8_cash_values。返回 (可读正余额的名字, 已跳过的名字)。"""
    if not cash:
        return [], list(found)
    live = [name for name in found if cash.get(name, 0) > 0]
    skipped = [name for name in found if name not in live]
    return live, skipped


def read_nt8_cash_value(account):
    """用 ATI 的 DLL 读账户现金。文件接口没有这个数，Accounts 标签页上的 Cash Value 走这里。"""
    if not account:
        return None
    cash = query_nt8_cash_values([account])
    if cash is not None and account not in cash:
        print(f"⚠️ 本机 ATI 已连接，但 {account} 没有有效的正数 Cash Value。请核对账户名、账户连接和现金列。")
    return cash.get(account) if cash else None


def _format_account_cash(name, cash):
    value = cash.get(name) if cash else None
    if not value:
        return name
    return "%s（现金 $%.2f）" % (name, value)


def choose_nt8_account(prefix):
    """仅一张空闲账户时自动选择。多张可选时让用户区分挑战和 funded，保留手填入口。"""
    choices = {}
    if prefix:
        found = discover_nt8_accounts(prefix)
        if not found:
            print("没有在 %s 最近的日志里找到 %s 开头的账户（请先在 NinjaTrader 连上账户）。" % (nt8_data_dir(), prefix))
            print("改为手动输入。")
        else:
            cash = query_nt8_cash_values(found)
            if cash is None:
                print("日志里见过这些 %s 账户，但 ATI 读不到现金，无法确认哪个还连着，改为手动输入。" % prefix)
                print("日志里的名字: " + "、".join(found))
            else:
                live, skipped = split_live_accounts(found, cash)
                if skipped:
                    print("未读到有效现金，跳过自动选择: " + "、".join(skipped))
                if not live:
                    print("日志中的账户均无有效现金，改为手动输入。")
                else:
                    locks = {name: _locked_by_other(name) for name in live}
                    free = [name for name, pid in locks.items() if not pid]
                    for name, pid in locks.items():
                        if pid:
                            print(f"已在跑、跳过: {name}（pid {pid}）")
                    if len(free) == 1:
                        chosen = free[0]
                        print("本窗口自动使用 " + _format_account_cash(chosen, cash))
                        claim_nt8_account(chosen)
                        return chosen
                    choices = {str(i): name for i, name in enumerate(free, 1)}
                    for number, name in choices.items():
                        print(f"  {number}. {_format_account_cash(name, cash)}")

    while True:
        try:
            prompt = "请选择账户序号或输入完整 NT8 账户名: " if choices else "请输入 NT8 账户名（Accounts 标签页 Name 列）: "
            account = input(prompt).strip()
        except EOFError:
            raise NinjaTraderError("无法读取输入")
        if choices and account.isdecimal():
            if account not in choices:
                print("错误: 账户序号无效")
                continue
            account = choices[account]
        if not account or any(c in account for c in ";\r\n\x00"):
            print("错误: 账户名为空或包含无效分隔符")
            continue
        if prefix and not account.upper().startswith(prefix.upper()):
            confirm = input("警告: 该账户名不以 %s 开头。仍要继续? (yes/no): " % prefix).strip().lower()
            if confirm not in ("y", "yes"):
                continue
        if account not in choices.values() and read_nt8_cash_value(account) is None:
            confirm = input("请先核实 NT8 中 %s 的账户连接和 ATI 开关。确认使用该账户? (yes/no): " % account).strip().lower()
            if confirm not in ("y", "yes"):
                continue
        other = _locked_by_other(account)
        if other:
            print("账户 %s 已有程序在跑（pid %s），请换一个" % (account, other))
            continue
        claim_nt8_account(account)
        return account


def create_client_or_none(account, instrument, incoming_dir=None, file_tag=None, logger_print=print):
    """尝试创建客户端; 缺少配置或 incoming 目录不可用时返回 None(仅记录信号模式)。"""
    try:
        client = NinjaTraderClient(account, instrument, incoming_dir, file_tag=file_tag)
        logger_print(f"NT8 ATI 指令目录已找到（未验证下单或成交）: 账户={client.account}, 合约={client.instrument}, tag={client.file_tag}")
        logger_print(f"OIF 指令目录: {os.path.abspath(client.incoming_dir)}")
        logger_print("⚠️ 请确认 NT8 客户端已登录且 ATI 开关已启用, 否则指令文件不会被执行")
        return client
    except Exception as e:
        logger_print(f"⚠️ NinjaTrader 客户端未启用: {e}")
        logger_print("⚠️ 将以【仅记录信号】模式运行（信号写入 SQLite 与日志，不实际下单）")
        return None


if __name__ == "__main__":
    # 只查现金，不领账户、不改数据库、不写 OIF，可与正在运行的策略分别使用。
    if len(sys.argv) != 3 or sys.argv[1] != "--cash" or not sys.argv[2].strip():
        sys.exit("只读查询用法: python ninjatrader_client.py --cash NT8账户名")
    name = sys.argv[2].strip()
    amount = read_nt8_cash_value(name)
    if amount is None:
        sys.exit(1)
    print(f"NT8 Cash Value 查询成功，{name} 现金 ${amount:,.2f}")
