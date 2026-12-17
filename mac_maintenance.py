#!/usr/bin/env python3
"""
Daily lightweight macOS maintenance & cleanup daemon:
- авто-ротация логов (потолок 5 МБ, сохраняет последние 500 строк);
- чистка старых краш-логов DiagnosticReports (> 14 дней);
- optional SQLite database pruning & WAL checkpoint (when configured via SQLITE_DB_PATH);
- сторож размера кэша Telegram (> 6 ГБ) и свободного места на диске (< 50 GiB) with optional Telegram alerts (throttled to at most once every 7 days).

По умолчанию работает в режиме просмотра (dry-run). Для реального выполнения: --go
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

HOME = Path.home()
BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "_state.json"
ENV_FILE = Path(os.environ.get("MAC_AUTOPILOT_ENV", str(BASE_DIR / ".env")))

MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB
KEEP_LOG_LINES = 500
DIAG_MAX_AGE_DAYS = 14
VINTED_SNAPSHOT_DAYS = 21
VINTED_RUNS_DAYS = 45
TG_CACHE_WARN_GB = 6.0
DISK_FREE_WARN_GIB = 50.0
ALERT_COOLDOWN_DAYS = 7

# Add any daemon/app log files you want auto-rotated (capped at MAX_LOG_BYTES)
LOG_FILES = [
    BASE_DIR / "maintenance.log",
]

VINTED_DB = Path(os.environ.get("SQLITE_DB_PATH", "")) if os.environ.get("SQLITE_DB_PATH") else BASE_DIR / "_none.db"
DIAG_DIR = HOME / "Library/Logs/DiagnosticReports"
TG_MEDIA_GLOB = "Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore/account-*/postbox/media"


def log(msg: str) -> None:
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, _, v = s.partition("=")
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def send_telegram(text: str, go: bool) -> bool:
    if not go:
        log(f"[dry-run] TG alert:\n{text}")
        return True
    env = read_env(ENV_FILE)
    token = env.get("TG_BOT_TOKEN")
    chat_id = env.get("TG_CHAT_ID")
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return bool(json.loads(resp.read().decode("utf-8")).get("ok"))
    except Exception as exc:
        log(f"Не удалось отправить уведомление в TG: {type(exc).__name__}")
        return False


def rotate_logs(go: bool) -> int:
    rotated = 0
    for path in LOG_FILES:
        if not path.exists() or not path.is_file():
            continue
        size = path.stat().st_size
        if size <= MAX_LOG_BYTES:
            continue
        log(f"Лог превысил 5 МБ ({size / (1024 * 1024):.1f} МБ): {path}")
        if not go:
            rotated += 1
            continue
        try:
            # Read tail safely from end of file (last 2 MB max so huge logs never OOM)
            read_window = min(size, 2 * 1024 * 1024)
            with path.open("rb") as f:
                f.seek(size - read_window)
                chunk = f.read().decode("utf-8", errors="replace")
            lines = chunk.splitlines()[-KEEP_LOG_LINES:]
            # Truncate in place so open file descriptors (launchd StandardOutPath) don't keep unlinked inode!
            with path.open("w", encoding="utf-8") as f:
                f.write("\n".join(lines) + ("\n" if lines else ""))
            rotated += 1
            log(f"  -> обрезан до последних {len(lines)} строк ({path.stat().st_size // 1024} КБ)")
        except Exception as exc:
            log(f"  -> ошибка ротации {path}: {exc}")
    return rotated


def clean_old_diagnostics(go: bool) -> int:
    if not DIAG_DIR.exists():
        return 0
    cutoff = time.time() - DIAG_MAX_AGE_DAYS * 86400
    removed = 0
    for p in DIAG_DIR.rglob("*"):
        if not p.is_file():
            continue
        try:
            if p.stat().st_mtime < cutoff:
                if go:
                    p.unlink()
                removed += 1
        except OSError:
            pass
    if removed:
        log(f"Старые краш-логи (> {DIAG_MAX_AGE_DAYS} дн.): {'удалено' if go else 'нашлось'} {removed}")
    return removed


def maintain_vinted_db(go: bool) -> None:
    if not VINTED_DB.exists():
        return
    now = int(time.time())
    snap_cutoff = now - VINTED_SNAPSHOT_DAYS * 86400
    runs_cutoff = now - VINTED_RUNS_DAYS * 86400
    try:
        con = sqlite3.connect(str(VINTED_DB), timeout=15.0)
        con.execute("PRAGMA busy_timeout = 15000")
        old_snaps = con.execute(
            "SELECT COUNT(*) FROM item_snapshots WHERE checked_at < ?", (snap_cutoff,)
        ).fetchone()[0]
        old_runs = con.execute(
            "SELECT COUNT(*) FROM scrape_runs WHERE started_at < ?", (runs_cutoff,)
        ).fetchone()[0]
        if not go:
            log(f"[dry-run] vinted_pl.db: устаревших snapshots={old_snaps}, runs={old_runs}")
            con.close()
            return
        if old_snaps:
            con.execute("DELETE FROM item_snapshots WHERE checked_at < ?", (snap_cutoff,))
        if old_runs:
            con.execute("DELETE FROM scrape_runs WHERE started_at < ?", (runs_cutoff,))
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("PRAGMA optimize")
        if old_snaps >= 5000:
            con.execute("VACUUM")
        con.close()
        db_mb = VINTED_DB.stat().st_size / (1024 * 1024)
        log(f"vinted_pl.db обслужена: удалено snapshots={old_snaps}, runs={old_runs}, размер={db_mb:.1f} МБ")
    except Exception as exc:
        log(f"Пропущено обслуживание vinted_pl.db (занята или ошибка): {exc}")


def dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                pass
    return total


def check_watchdogs(go: bool, state: dict) -> None:
    now = time.time()
    cooldown = ALERT_COOLDOWN_DAYS * 86400

    # 1. Telegram media cache watchdog
    tg_bytes = sum(dir_size_bytes(p) for p in HOME.glob(TG_MEDIA_GLOB) if p.is_dir())
    tg_gb = tg_bytes / (1024 ** 3)
    log(f"Telegram media кэш: {tg_gb:.2f} ГБ")
    if tg_gb >= TG_CACHE_WARN_GB and (now - state.get("last_tg_warn", 0)) > cooldown:
        ok = send_telegram(
            f"🧹 <b>Кэш Telegram вырос до {tg_gb:.1f} ГБ</b>\n"
            f"Открой Telegram → Настройки → Данные и память → Использование памяти и поставь лимит 5 ГБ.",
            go=go,
        )
        if ok and go:
            state["last_tg_warn"] = now

    # 2. Free disk space watchdog
    usage = shutil.disk_usage("/System/Volumes/Data")
    free_gib = usage.free / (1024 ** 3)
    log(f"Свободно на SSD: {free_gib:.1f} GiB")
    if free_gib < DISK_FREE_WARN_GIB and (now - state.get("last_disk_warn", 0)) > cooldown:
        ok = send_telegram(
            f"💾 <b>На Mac осталось {free_gib:.1f} ГБ свободно</b>\n"
            f"Пора почистить Загрузки / кэши.",
            go=go,
        )
        if ok and go:
            state["last_disk_warn"] = now


def main() -> int:
    go = "--go" in sys.argv
    log(f"Старт обслуживания Mac ({'ДЕЛАЮ' if go else 'ПРОСМОТР'})")
    state = load_state()
    rotate_logs(go)
    clean_old_diagnostics(go)
    maintain_vinted_db(go)
    check_watchdogs(go, state)
    if go:
        state["last_run"] = datetime.datetime.now().isoformat(timespec="seconds")
        save_state(state)
    log("Обслуживание завершено.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
