<div align="center">

# 🎯 Roblox Classic Limited Sniper

**Free, open-source async Python sniper for Classic Roblox Limiteds — built for everyday players, safe guardrails, and zero RAP-trap buys.**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![AsyncIO & aiohttp](https://img.shields.io/badge/Async-aiohttp-2C5BB4?style=for-the-badge&logo=aiohttp&logoColor=white)](https://docs.aiohttp.org/)
[![Roblox Collectibles API](https://img.shields.io/badge/Roblox-Collectibles%20API-00A2FF?style=for-the-badge&logo=roblox&logoColor=white)](https://www.roblox.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=for-the-badge)](LICENSE)

*Plug-and-play Windows launcher · Hard Robux reserve floor · Classic-only non-UGC/non-face filter · Anti-projected & anti-RAP-spike math · Safe Dry-Run & Discord alerts*

</div>

---

## 🔒 Open-Source & Safe to Verify

Never paste your `.ROBLOSECURITY` cookie into a program without checking what it does first. This project is **100% open source** and small enough to audit in 2 minutes:

- Your cookie is read **only** from your local `.env` file ([config.py](config.py)) and sent **only** to official `*.roblox.com` endpoints in [client.py](client.py).
- The only other network requests are public read-only calls to `api.rolimons.com` (no cookie sent) and your own optional `DISCORD_WEBHOOK_URL` (no cookie sent).
- Starts in **`DRY_RUN=true`** by default—**zero Robux can be spent** until you manually edit `.env` and change `DRY_RUN=false`.

---

## 🚀 Easy 3-Step Windows Setup (No Coding Needed)

### Step 1 — Install Python
Download and install **Python 3.11+** from **[python.org/downloads](https://www.python.org/downloads/)**.
> [!IMPORTANT]
> On the very first screen of the Python installer, make sure you check **"Add python.exe to PATH"** at the bottom!

### Step 2 — Download This Project
1. Click the green **`<> Code`** button at the top of this page and click **`Download ZIP`**.
2. Right-click the downloaded ZIP file → **`Extract All...`** to any folder (for example, your Desktop).

### Step 3 — Double-Click `start_sniper.bat`
1. Open the extracted folder and double-click **`start_sniper.bat`**.
2. On the first run, it will **automatically**:
   - Create an isolated Python environment and install dependencies
   - Create your `.env` config file and open it in Notepad
3. Paste your `.ROBLOSECURITY` cookie after `ROBLOSECURITY=`, press **`Ctrl + S`** to save, close Notepad, and double-click **`start_sniper.bat`** again!

<details>
<summary><b>🍪 How to find your .ROBLOSECURITY cookie (Click to expand)</b></summary>

1. Open **[roblox.com](https://www.roblox.com/)** in Chrome, Edge, Brave, or Opera while logged in.
2. Press **`F12`** (or right-click the page → **Inspect**).
3. Click the **Application** tab at the top (click `>>` if hidden).
4. In the left sidebar, expand **Cookies** → click `https://www.roblox.com`.
5. Click **`.ROBLOSECURITY`**, copy the entire **Value** (including the `_|WARNING:-DO-NOT-SHARE-THIS.--...` part at the start), and paste it into `.env` right after `ROBLOSECURITY=`.

> [!CAUTION]
> **NEVER share your `.ROBLOSECURITY` cookie or `.env` file with anyone**—not even in screenshots or DMs. Anyone with that cookie has full access to your account.

</details>

<details>
<summary><b>💻 Manual CLI Setup (macOS / Linux / Developers)</b></summary>

```bash
git clone https://github.com/jjkingty/roblox-limited-sniper.git
cd roblox-limited-sniper
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env and paste your .ROBLOSECURITY cookie
python -u main.py
```

</details>

---

## ✨ Key Features

- **⚡ Zero Slow Calls on the Buy Path** — Rolimon's valuations, Classic Roblox metadata checks, and 7-day resale medians are pre-computed in memory on background loops. When a deal drops, the hot path makes a single `GET /resellers` over a pre-warmed IPv4 TLS socket and fires `POST /purchase-resale`.
- **🛡️ Hard Balance Reserve Floor** — Set `MIN_ROBUX_RESERVE` in `.env` so the sniper **never** spends Robux you want to keep (`(balance - item_price) >= MIN_ROBUX_RESERVE`). Fails closed if balance cannot be verified, plus enforces `MAX_PRICE_PER_SNIPE` and `MAX_SPEND_PER_SESSION`.
- **🏛️ Classic Roblox Limiteds Only (Fail-Closed Allowlist)** — Dynamically builds up to **240** high-liquidity targets:
  - Strictly requires Roblox official creator (`creatorTargetId == 1`) + `Limited` / `LimitedUnique` (**zero UGC limiteds**).
  - Hard-bans Faces (`AssetTypeId 18`), Dynamic Heads (`79`), Gears (`19`), promo/egg/filler junk, and fails closed on unknown `AssetTypeId`s.
  - Excludes all Rolimon's `projected` items and requires proven 7-day sales volume (`MIN_SALES_7D=7`).
- **📉 Anti-RAP-Spike Math** — Computes each item's spike-resistant baseline as `min(rolimons_value, min(rap, median_7d))` and applies tiered discounts (`18%` off clean baseline for High/Amazing valued classics, `22%` off for Normal valued & proven-liquid unvalued classics).
- **🧪 Safe Dry-Run & Discord Alerts** — Test freely with `DRY_RUN=true`: logs every deal it *would* have bought to `deals.log` (price, Value, RAP, % discount, latency) and optionally pings a Discord webhook.
- **🚦 Rate-Limit & Challenge Protection** — Clean `429` backoff plus **immediate pause** (zero blind retries) on any Roblox `blocksession`, `rblx-challenge-*` header, or `401` response.
- **👻 Optional Hidden Background Mode (Windows):**
  - `start_sniper.bat` — visible terminal with live status bar (`DRY RUN / LIVE`, Reserve, Balance, Targets, Checks/sec)
  - `start_background.bat` — runs silently in the background with no open window (`pythonw.exe`)
  - `view_logs.bat` — checks running status, `deals.log`, and live `sniper.log`
  - `stop_background.bat` — cleanly stops the hidden background process

---

## 🏗️ How It Works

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

## ⚙️ Configuration Reference (`.env`)

| Variable | Default | What It Does |
| :--- | :---: | :--- |
| `DRY_RUN` | `true` | `true` = test mode (no Robux spent); `false` = live buying |
| `MIN_ROBUX_RESERVE` | `0` | Robux floor you **never** want spent (e.g. `2000` always keeps ≥2k R$) |
| `MAX_PRICE_PER_SNIPE` | `5000` | Maximum Robux allowed for any single item |
| `MAX_SPEND_PER_SESSION` | `10000` | Total Robux cap per session before stopping automatically |
| `MIN_DISCOUNT_PCT` | `0.18` | Minimum discount (`18%` off clean baseline, ~`23–28%` off Value) for High/Amazing demand (`>= 3`) |
| `LOWER_DEMAND_DISCOUNT_PCT` | `0.22` | Deeper discount (`22%`) for Normal valued & proven-liquid unvalued classics (`< 3`) |
| `MIN_DEMAND` | `2` | Rolimon's minimum demand for valued tier (`2=Normal`, `3=High`, `4=Amazing`) |
| `MIN_SALES_7D` | `7` | Minimum verified Roblox sales in the last 7 days |
| `INCLUDE_LIQUID_UNVALUED` | `true` | Dynamically adds top classic unvalued wearables by favorites (up to `MAX_TARGETS`) |
| `MAX_TARGETS` | `240` | Maximum allowlisted targets (fits cleanly into 2 fast 120-item batches) |
| `POLL_INTERVAL_SECONDS` | `1.6` | Delay between catalog sweeps (safe against rate limits) |
| `CHALLENGE_PAUSE_SECONDS` | `600` | Immediate cooldown if Roblox returns `blocksession` or a challenge |

---

## ❓ FAQ & Realistic Expectations

**Why does `Targets: 23/240 (warming 240)` climb slowly for the first few minutes?**
Your 23 Rolimon's-valued classics start polling immediately on second 0. Over the first ~8 minutes, the background pre-warmer gently verifies 7-day sales volume (`>= 7`) and 7-day median prices for the top 217 unvalued wearables (starting with the most popular ones like *Shaggy* and *Snow Leopard Fedora*) so you never buy stale-RAP or dead items.

**What kind of deals can this realistically catch on a home PC?**
- **Realistic sweet spot:** **18%–30%+ deals** on classic liquid wearables (great for keeping, trading up, or feeding a Trade Bot without paying Roblox's 30% resale tax).
- **Honest note on 50% "fat-finger" snipes:** Paid commercial snipers run US-East servers (`~10ms` ping) + huge rotating proxy pools polling `/resellers` directly. A free single-account home-PC sniper can occasionally catch a deep 30–40%+ drop during quiet hours, but its real strength is consistently catching clean **18–30%** deals that paid Robux-flipping bots ignore.

**How do I turn on real buying once dry-run logs look good?**
Open `.env`, double-check `MIN_ROBUX_RESERVE`, `MAX_PRICE_PER_SNIPE`, and `MAX_SPEND_PER_SESSION`, change `DRY_RUN=false`, save, and restart `start_sniper.bat`.

---

## 🧪 Running Unit Tests

```bash
python -m unittest discover -s tests -v
```

---

## ⚠️ Disclaimer

Provided for educational and personal automation purposes. Automated buying uses live Robux balances—always test in `DRY_RUN=true` first and use at your own risk in accordance with Roblox's Terms of Use.

<div align="center">
  <sub>Built by <a href="https://github.com/jjkingty">JJ (@jjkingty)</a> · MIT Licensed</sub>
</div>
