<div align="center">

# 🎯 Roblox Classic Limited Sniper

**High-speed, async Python sniper for Classic Roblox Limiteds — built for safety, sub-250ms hot-path execution, and zero RAP-trap buys.**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![AsyncIO & aiohttp](https://img.shields.io/badge/Async-aiohttp-2C5BB4?style=for-the-badge&logo=aiohttp&logoColor=white)](https://docs.aiohttp.org/)
[![Roblox Collectibles API](https://img.shields.io/badge/Roblox-Collectibles%20API-00A2FF?style=for-the-badge&logo=roblox&logoColor=white)](https://www.roblox.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=for-the-badge)](LICENSE)

*Pre-computed classic allowlists · Hard Robux reserve floor · Anti-projected & anti-RAP-spike math · Dry-run & Discord alerts · One-click Windows launchers*

</div>

---

## ✨ Highlights

- **⚡ Zero Slow Calls on the Buy Path** — Rolimon's valuation data, Roblox Classic metadata verification, and 7-day resale medians are all pre-computed in memory on background timers. When a deal drops, the hot path makes a single `GET /resellers` over a pre-warmed IPv4 TLS socket and fires `POST /purchase-resale` immediately.
- **🛡️ Hard Balance Reserve Floor (Non-Negotiable)** — Configure `MIN_ROBUX_RESERVE` so the sniper **never** dips into your protected balance (`(balance - item_price) >= MIN_ROBUX_RESERVE`). Fails closed if live balance cannot be verified, plus enforces `MAX_PRICE_PER_SNIPE` and `MAX_SPEND_PER_SESSION` atomically under a lock.
- **🏛️ Classic Roblox Limiteds Only (Fail-Closed Allowlist)** — Automatically filters Rolimon's `itemdetails` and verifies every candidate against Roblox's Catalog API:
  - Strictly requires Roblox official creator (`creatorTargetId == 1`) + `Limited` / `LimitedUnique` (**zero UGC limiteds**).
  - Hard-bans Faces (`AssetTypeId 18`), Dynamic Heads (`79`), Gears (`19`), and fails closed on any unknown `AssetTypeId`.
  - Drops all Rolimon's `projected` items and enforces configurable minimum demand (`MIN_DEMAND=2` Normal+).
- **📉 Anti-RAP-Spike Valuation Math** — Computes each item's spike-resistant baseline as `min(rolimons_value, min(rap, median_7d))` and applies tiered discounts (`MIN_DISCOUNT_PCT=0.18` for High/Amazing valued classics, `LOWER_DEMAND_DISCOUNT_PCT=0.22` for Normal valued & proven-liquid unvalued classics).
- **🧪 Safe Dry-Run & Discord Webhooks** — Starts in `DRY_RUN=true` by default: runs the full live detection loop, logs every qualifying deal to `deals.log` with Value, RAP, % discount, and detection latency (ms), and optionally pings Discord without calling the purchase endpoint.
- **🚦 Rate-Limit & Challenge Protection** — Coexists safely alongside separate Trade Bots on the same IP with clean `429` backoff, per-listing cooldowns, and **immediate pause** (zero blind retries) on any `blocksession`, `rblx-challenge-*` header, or `401` response.
- **🖥️ One-Click Windows Launchers** — Includes both a live-status terminal launcher (`start_sniper.bat`) and silent background runners (`start_background.bat`, `view_logs.bat`, `stop_background.bat`).

---

## 🏗️ Architecture

```mermaid
flowchart LR
    subgraph BG["Background Loops (Zero Hot-Path Overhead)"]
        R["Rolimon's itemdetails\n(every 10 min)"] --> V["Roblox Catalog Metadata\nClassic + Non-Face + Non-UGC"]
        V --> M[("In-Memory Allowlist\nPre-computed max_buy_price")]
        L["Resale-Data Pre-Warmer\n7d Median + Volume + TLS Keep-Alive"] --> M
    end

    subgraph HOT["Hot Detection & Snipe Path"]
        P["Catalog Batch Poller\n(120 items/POST, IPv4)"] --> C{"O(1) Allowlist\n+ Reserve Floor Check"}
        C -- "Deal Found" --> RS["GET /resellers\n(Pre-warmed TLS)"]
        RS --> G{"Exact Price\n+ Atomic Reserve Lock"}
        G -- "DRY_RUN=true" --> D["Log deals.log\n+ Discord Alert"]
        G -- "DRY_RUN=false" --> BUY["POST /purchase-resale\n(Collectibles API)"]
    end

    M -. "O(1) Lookup" .-> C
```

---

## 🚀 Quick Start

### 1. Clone & Set Up Environment
```bash
git clone https://github.com/jjkingty/roblox-limited-sniper.git
cd roblox-limited-sniper
python -m venv .venv
```

Activate the virtual environment and install dependencies:

**Windows (PowerShell):**
```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**macOS / Linux:**
```bash
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure `.env`
Copy `.env.example` to `.env` and add your `.ROBLOSECURITY` cookie:

```env
ROBLOSECURITY=_|WARNING:-DO-NOT-SHARE-THIS.--...
DISCORD_WEBHOOK_URL=

# Keep true while testing; switch to false when ready to buy live
DRY_RUN=true

# Hard Financial Guardrails
MIN_ROBUX_RESERVE=3700
MAX_PRICE_PER_SNIPE=6500
MAX_SPEND_PER_SESSION=13500

# Profitability & Allowlist Filters
MIN_DISCOUNT_PCT=0.18
LOWER_DEMAND_DISCOUNT_PCT=0.22
MIN_DEMAND=2
MIN_SALES_7D=7
INCLUDE_LIQUID_UNVALUED=true
MAX_TARGETS=240
MIN_UNVALUED_FAVORITES=4000
MIN_BASELINE_VALUE=1000
MAX_BASELINE_VALUE=25000
MAX_UNVALUED_BASELINE=9500

# Rate-Limit & Challenge Safety
POLL_INTERVAL_SECONDS=1.6
REQUEST_TIMEOUT_SECONDS=8.0
CHALLENGE_PAUSE_SECONDS=600
```

> [!CAUTION]
> **Never share or commit your `.env` file or `.ROBLOSECURITY` cookie.** `.env`, `deals.log`, `sniper.log`, and `sniper.pid` are all excluded via `.gitignore`.

### 3. Run the Sniper

- **Windows (One-Click Terminal with Live Status Bar):** Double-click **`start_sniper.bat`**
- **Windows (Silent Hidden Background Mode):**
  - `start_background.bat` — starts silently with no open window (`pythonw.exe`)
  - `view_logs.bat` — shows running status, recent `deals.log`, and live `sniper.log`
  - `stop_background.bat` — stops the background process cleanly
- **Cross-Platform CLI:**
  ```bash
  python -u main.py
  ```

---

## ⚙️ Configuration Reference

| Variable | Default | Description |
| :--- | :---: | :--- |
| `DRY_RUN` | `true` | Simulates snipes and logs/alerts without calling the purchase endpoint |
| `MIN_ROBUX_RESERVE` | `3700` | Protected balance floor — refuses any live buy leaving less than this |
| `MAX_PRICE_PER_SNIPE` | `6500` | Maximum Robux allowed on a single item purchase |
| `MAX_SPEND_PER_SESSION` | `13500` | Hard cumulative Robux cap per session |
| `MIN_DISCOUNT_PCT` | `0.18` | Minimum discount (`18%` off clean baseline, ~`23–28%` off Value) for High/Amazing demand (`>= 3`) |
| `LOWER_DEMAND_DISCOUNT_PCT` | `0.22` | Deeper discount (`22%`) for Normal valued & proven-liquid unvalued classics (`< 3`) |
| `MIN_DEMAND` | `2` | Rolimon's minimum demand for valued tier (`2=Normal`, `3=High`, `4=Amazing`) |
| `MIN_SALES_7D` | `7` | Minimum 7-day sales volume (verified in background before unvalued classics activate) |
| `INCLUDE_LIQUID_UNVALUED` | `true` | Dynamically adds top classic unvalued wearables by favorites (up to `MAX_TARGETS`) |
| `MAX_TARGETS` | `240` | Maximum allowlisted targets (fits cleanly into 2 fast 120-item catalog batches) |
| `POLL_INTERVAL_SECONDS` | `1.6` | Delay between catalog sweeps (safe for sharing an IP with a Trade Bot) |
| `CHALLENGE_PAUSE_SECONDS` | `600` | Immediate cooldown if Roblox returns `blocksession` or a challenge header |

---

## 🧪 Running Tests

The project ships with a built-in `unittest` suite verifying the reserve floor, per-snipe cap, UGC/Face/Projected/unknown-AssetType exclusions, anti-RAP-spike math, `blocksession` detection, and dry-run isolation:

```bash
python -m unittest discover -s tests -v
```

---

## 📁 Project Structure

```text
roblox-limited-sniper/
├── main.py                # Entrypoint, rotating logs, PID lock & task orchestration
├── config.py              # Typed .env configuration & validation
├── client.py              # IPv4 aiohttp sessions, CSRF rotation, 429 & challenge guard
├── rolimons.py            # Pre-computed Classic Limited allowlist & anti-RAP-spike math
├── sniper.py              # Hot poll/buy engine, reserve floor guard & TLS pre-warmer
├── notifier.py            # Optional Discord webhook embed alerts
├── liquid_targets.py      # Optional curated liquid classic wearables list
├── tests/test_sniper.py   # Automated safety & valuation unit tests
├── start_sniper.bat       # One-click Windows terminal launcher with live status bar
├── start_background.bat   # Silent Windows background launcher
├── view_logs.bat          # Live status & log viewer for background mode
├── stop_background.bat    # Clean background stopper
└── .env.example           # Template configuration
```

---

## ⚠️ Disclaimer

This project is provided for educational and personal automation purposes. Automated purchasing interacts with live Roblox account balances — always test thoroughly in `DRY_RUN=true` mode first and use at your own risk in accordance with Roblox's Terms of Use.

<div align="center">
  <sub>Built by <a href="https://github.com/jjkingty">JJ (@jjkingty)</a> · MIT Licensed</sub>
</div>
