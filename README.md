# mac-autopilot — Lightweight Open-Source macOS Maintenance Daemon

> **Zero-dependency Python + `launchd` maintenance script for macOS — a transparent, safe, free alternative to bloated disk-cleaner apps. Dry-run by default (`--go` to apply).**

### What It Does
- **Automatic log rotation:** Caps configured daemon/app logs at `5 MB`, keeping the latest `500` lines in place
- **Crash report pruning:** Removes macOS `~/Library/Logs/DiagnosticReports` older than `14` days
- **Telegram cache watchdog:** Monitors the macOS Telegram Desktop media cache (`> 6 GB`) and warns you without deleting anything silently
- **Free disk space guard:** Checks `/System/Volumes/Data` (`< 50 GiB` threshold)
- **Cooldown-throttled alerts:** Optional Telegram notifications via Bot API (at most once every `7` days per alert key, persisted in `_state.json`)
- **Optional SQLite upkeep:** Prunes stale snapshots & runs WAL checkpoint when `SQLITE_DB_PATH` is set

### Quick Start
```bash
# Dry-run preview (makes zero changes)
python3 mac_maintenance.py

# Apply rotation & cleanup
python3 mac_maintenance.py --go
```
Configure `LOG_FILES` directly in `mac_maintenance.py` and optionally copy `.env.example` → `.env` for Telegram alerts. Schedule daily via macOS `launchd` (`~/Library/LaunchAgents/`) or `cron`.

### License
MIT
