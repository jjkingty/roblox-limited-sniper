import asyncio
import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import signal
import sys

from client import RobloxClient
from config import BASE_DIR, SniperConfig
from notifier import DiscordNotifier
from sniper import LimitedSniper

log = logging.getLogger("sniper.main")


def _resolve_path(path_str: str) -> Path:
    path = Path(path_str)
    return path if path.is_absolute() else BASE_DIR / path


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def setup_logging(config: SniperConfig) -> None:
    log_path = _resolve_path(config.runtime_log_path)
    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d | %(levelname)-7s | %(name)-16s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2_000_000,
        backupCount=2,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    handlers: list[logging.Handler] = [file_handler]
    # Under pythonw.exe (hidden background mode), sys.stderr is None
    if sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        handlers.append(stream_handler)

    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)


def _acquire_pid_lock(pid_path: Path) -> bool:
    if pid_path.exists():
        try:
            existing_pid = int(pid_path.read_text(encoding="utf-8").strip())
            if existing_pid != os.getpid() and _is_pid_running(existing_pid):
                log.warning(
                    "Sniper is already running (PID %d). Refusing to start duplicate instance.",
                    existing_pid,
                )
                return False
        except (ValueError, OSError):
            pass
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    return True


def _release_pid_lock(pid_path: Path) -> None:
    try:
        if pid_path.exists() and pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_path.unlink()
    except OSError:
        pass


async def run() -> None:
    config = SniperConfig()
    setup_logging(config)
    config.validate()

    pid_path = _resolve_path(config.pid_file_path)
    if not _acquire_pid_lock(pid_path):
        return

    client = RobloxClient(config)
    notifier = DiscordNotifier(client, config)
    sniper = LimitedSniper(client, config, notifier)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        for attempt in range(1, 4):
            try:
                await client.start()
                await sniper.refresh_targets()
                break
            except Exception as exc:
                if client.is_challenge_paused() or attempt == 3:
                    raise
                log.warning(
                    "Startup attempt %d/3 failed (%s: %s) — retrying in 2s...",
                    attempt,
                    type(exc).__name__,
                    str(exc) or "timeout",
                )
                await client.close()
                await asyncio.sleep(2.0)

        bal_str = f"{client.robux_balance:,} R$" if client.robux_balance is not None else "unknown"
        mode_str = "DRY RUN" if config.dry_run else "LIVE"
        sniper._record_deal(
            f"--- Session started | mode={mode_str} | targets={len(sniper.targets)} | "
            f"discount>={config.min_discount_pct * 100:.0f}% (lower-demand>={config.lower_demand_discount_pct * 100:.0f}%) | "
            f"reserve={config.min_robux_reserve:,} R$ | max/snipe={config.max_price_per_snipe:,} R$ | "
            f"session_cap={config.max_spend_per_session:,} R$ | balance={bal_str} ---"
        )
        sniper._update_status_line(0.0, 0.0, force=True)
        tasks = [
            asyncio.create_task(client.csrf_refresh_loop(stop_event), name="csrf-refresh"),
            asyncio.create_task(sniper.rolimons_refresh_loop(stop_event), name="allowlist-refresh"),
            asyncio.create_task(sniper.liquidity_prewarm_loop(stop_event), name="liquidity-prewarm"),
            asyncio.create_task(sniper.poll_loop(stop_event), name="catalog-poller"),
        ]
        await stop_event.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await client.close()
        _release_pid_lock(pid_path)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except (ValueError, RuntimeError) as exc:
        print(f"\n[SETUP / STARTUP ERROR] {exc}\n", file=sys.stderr)
        sys.exit(1)
