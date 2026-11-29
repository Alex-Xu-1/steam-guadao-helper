**For Chinese, [click here](#chinese).** 中文说明请[点这里](#chinese)。

# Guadao Helper (挂刀助手)

A semi-automatic tool for turning cash into discounted Steam Wallet balance ("guadao" / 挂刀): buy CS2 items with cash on BUFF or Youpin, sell them on the Steam Community Market, and keep the wallet balance. The program checks prices, computes ratios, builds shopping lists, checks inventory, sends reminders and keeps the books. Anything that touches your accounts (ordering, accepting trades, listing, mobile confirmations) is done by you; the program tells you what to do and waits.

**Safety boundary**: the program reads only public market data and your public Steam inventory. It **never asks for passwords, token files (maFile), API keys or platform cookies**, and never places orders, lists items or confirms trades for you.

Requires Python 3.10+ and only the standard library; nothing to install. macOS only for the native app. **The user interface is in Chinese.**

## Quick start

### Get the code

```bash
git clone --recursive https://github.com/Alex-Xu-1/steam-guadao-helper.git
cd steam-guadao-helper
```

`--recursive` also downloads the submodule `vendor/steam-hangdao-calc`. If you already cloned without it:

```bash
git submodule update --init
```

The submodule is optional: it is only used by the alternative item-selection engine (`--engine hangdao`). Everything else works without it.

### Install the app

Run this once, and again after every code update:

```bash
bash scripts/build_mac_app.sh
```

It compiles a **native Mac app** and installs it into Applications (/Applications if writable, otherwise ~/Applications). Open **挂刀助手** from Launchpad, Finder or Spotlight. The window is a system WebKit window with its own Dock icon; right-click the icon → Options → **Keep in Dock**. There are six pages:

| Page | What it does |
|---|---|
| Overview | Current batch progress, trade-protection countdown, total spent and saved, market ratio trend (market baseline), **events and guadao cycle board** |
| Current batch | A step-by-step wizard; each step is marked "automatic" or "needs you", with buttons and instructions. **Several batches can run in parallel** (switcher bar at the top), and every step can **go back to the previous step** |
| Market | Guadao index chart (7 / 30 / 90 days / all), switchable between the **market baseline** (fixed sample, unaffected by settings) and **my filter**; scan items with good current ratios, then start a batch from the selection or blacklist items |
| Wishlist | CN price, **historical low**, **price chart** (SteamDB-style: range buttons, drag to zoom, hover for the price and the low at that time, stepped low line), **next expected low**, player count, **review rating**; store pages open in the Steam client; target-price / historical-low / discount alerts; **event calendar** (Steam sales converted from 10:00 Pacific to your local time, plus CS2 Majors, holidays and other risk windows) and "when to start topping up" advice (including whether the current batch pays out before the sale, and a **purchase order**); start a batch from current prices or sale estimates (historical lows); record purchased games and their real cash cost |
| Ledger | All batches and line items; **trade-protection loss** (planned vs actual proceeds); **item track record**; one-click export to Excel (with formulas) and CSV |
| Setup & settings | First-time checklist, Steam profile link, item selection criteria, ratio alerts, item blacklist, **ledger backup and restore**, **logs and diagnostics bundle** |

- Steam / BUFF / Youpin links open in **your usual browser**, where you are logged in to Steam and have Steam Economy Enhancer installed.
- **Closing the window does not quit**: the app stays in the Dock and keeps running in the background, reminding you about trade-protection unlocks, listing changes and wishlist price drops, recording the market baseline hourly and backing up the ledger daily. Click the Dock icon (or Window → Show Main Window, ⌘0) to reopen; **⌘Q** quits completely and stops the background server. Progress is saved in `data/ledger.db`.
- The View menu has Reload (⌘R), Restart background server (⌘⇧R), Open data folder and View log. If the server exits unexpectedly, a "Restart server" button appears in the window.
- After updating and reinstalling, the app asks the old server to exit, so it never connects to old code.
- The app is only a shell; the code still runs from the project folder. **If you move the project folder**, run `bash scripts/build_mac_app.sh` again.
- Building the native app needs `swiftc` from Xcode or the Command Line Tools (`xcode-select --install`). Without it the script falls back to a standalone Chrome window, which has no Dock icon of its own and exits about 3 minutes after the window closes.
- If macOS says it cannot verify the developer on first launch, right-click the app in Finder → Open.
- You can also run `python3 -m guadao` in a terminal to open the GUI (Chrome window mode).
- The native shell source is `scripts/macos/GuadaoApp.swift`.

## A full batch

| Step | Who | What the program does |
|---|---|---|
| 1 Target balance | You | Enter the target amount; an 8% margin is added |
| 2 Pick items | **Automatic** | Take high-liquidity BUFF candidates from SkinPan (skipping the blacklist) → re-check with live Steam CNY prices (the lower of lowest listing and 24h median sale) → filter by ratio, volume and price range → push down items that lost money before (**track record**) → **fill the target from best ratio down** (v0.12): per item at most 1/4 of Steam daily volume (v0.13.2: volume is the smaller of today and the median of recent re-checks; at most 3 for items under 30 sales a day; an "expected sell-out" column, red above 1 day), at most "target × margin × max(1.6 / item types, 35%)" per item, item types as an upper bound, stop once the target is reached. Each row says why it was picked and which cap it hit; "see what wasn't picked" lists top-ratio items left out and why (too expensive, target reached, in another batch, blacklisted), with one-click add. **Risk guardrails** (v0.13): skip items with weekly volatility above 10% or a 7-day rise above 15% (a fresh spike makes the ratio look better than it is); limits editable in settings. An extra "risk-adjusted ratio" column (ratio ÷ (1 − weekly volatility)) is for comparison only; ranking stays by ratio until backtests decide → replace unit prices with the live lowest listing on the buy platform (BUFF or Youpin) and recompute ratios. If one batch cannot reach the target, suggest **how many batches, how much each, and roughly how many days** |
| 3 Order | You | Open each BUFF item page (with a Youpin comparison link), refresh live prices any time, record actual quantity and unit price |
| 4 Receive | You + automatic check | Remind you to accept the offer on Steam; compare public inventory before and after to confirm how many arrived |
| 5 Trade protection | **Automatic** | Compute when items become sellable, create a calendar reminder (.ics), send a system notification when it ends |
| 6 List | You + automatic pricing | Fetch live Steam prices for suggested listing prices and expected proceeds; open the inventory page and list in bulk with Steam Economy Enhancer; "commodity" items such as cases, stickers and TF2 keys can use Steam's official bulk listing page |
| 7 Mobile confirm | You | Remind you to check and confirm everything |
| 8 Record sales | You + automatic monitor | The **listing monitor** checks every 30 minutes whether listings were undercut or items returned to inventory, notifies on changes and lets you edit listing prices; you enter sales from your market history, and the program applies Steam fee rules to compute proceeds and the actual ratio, then exports the ledger. Poor performers are suggested for the blacklist |

## Command line (fallback)

The GUI and the CLI share the same business logic (`guadao/flow.py`) and the same ledger.

```bash
python3 -m guadao init                 # first-time setup
python3 -m guadao batch                # start a batch or resume; type q to quit any time
python3 -m guadao scan                 # market only
python3 -m guadao status               # batch progress, trade-protection countdown
python3 -m guadao report               # totals + market ratios from past scans + ledger export
python3 -m guadao export               # export Excel (with formulas) and CSV ledgers
python3 -m guadao links                # useful links
python3 -m guadao watch --below 0.78   # for cron: notify when the ratio drops below a threshold
python3 -m guadao batch --engine hangdao   # pick items with the open-source steam-hangdao-calc (more conservative; needs the submodule)
```

## Ledger

- Recorded automatically in `data/ledger.db`, and written to `data/exports/` when a batch completes or on "Export":
  - `账本.xlsx`: three sheets. In "details", total cost, actual ratio and savings are formulas; "batches" sums the details with SUMIF; "summary" covers all completed batches. Edit a number in the details and the other sheets recalculate
  - `ledger.csv`: one row per item per batch, with planned price, actual buy price, receive time, sellable time, listing price, sale price, proceeds and actual ratio
  - `batches.csv`: one summary row per batch
- You can also keep books by hand: copy `templates/ledger_template.csv` and open it in Excel or Numbers.

## Open-source projects and data sources used

| Project | Where | How |
|---|---|---|
| [Steam Economy Enhancer](https://github.com/Nuklon/Steam-Economy-Enhancer) (MIT) | Step 6 bulk listing | Userscript, [one-click install](https://raw.githubusercontent.com/Nuklon/Steam-Economy-Enhancer/master/code.user.js) |
| [steam-hangdao-calc](https://github.com/skysskkyy/steam-hangdao-calc) (MIT) | Step 2 optional engine | `vendor/` submodule; `--engine hangdao` calls its market and recommendation modules; its BUFF login and Chrome cookie reading are not used |
| [cs2-marketplace-ids](https://github.com/ModestSerhat/cs2-marketplace-ids) | Open BUFF / Youpin item pages directly | Public data, cached 7 days |
| [SkinPan](https://skinpan.com/zh/steam-balance) | Step 2 candidates | Public API |
| BUFF item info API | Steps 2–3 live prices (BUFF as buy platform) | The public API BUFF's own web pages use, no login, at most once every 2.5 s |
| Youpin item list API | Steps 2–3 live prices (Youpin as buy platform) | The public API Youpin's item pages use (`GetCsGoPagedList`), no login, `MinPrice` as lowest listing, at most once every 2.5 s. No no-login API was found for C5, so C5 gets no live prices |
| Steam store APIs | Wishlist | Store search, CN prices, public wishlist (IWishlistService), player counts (GetNumberOfCurrentPlayers), reviews |
| [IsThereAnyDeal API](https://github.com/IsThereAnyDeal/API) | Wishlist historical lows and price charts | Optional. Needs a free API key entered in settings; the key stays on your machine and is sent only in a request header to api.isthereanydeal.com; the UI shows only its last 4 characters |

Deliberately not integrated: Steamauto auto-accept, steamguard-cli / ASF auto-confirm, and any tool that needs token files or cookies. See the [top-up manual](docs/guadao-top-up-manual-en.html) ([中文版](docs/挂刀充值手册.html); download and open in a browser) for why.

## Scheduled alerts (optional)

Notify when the ratio reaches a threshold, e.g. scan every 2 hours:

```bash
crontab -e
# add a line (adjust the path to your clone):
0 */2 * * * cd ~/steam-guadao-helper && /usr/bin/python3 -m guadao watch --below 0.78 >> data/watch.log 2>&1
```

## Known limitations

- SkinPan's third-party prices are converted from USD and differ from live BUFF prices; when ordering, the platform's price wins, and the program recomputes ratios from the prices you enter.
- Steam's price API allows about 20 requests per minute, so re-checking 25 items takes about 1.5 minutes. On rate limiting (429) it cools down 60 / 120 / 180 s and continues, with a countdown in the progress bar; only after a 4th 429 or more than 10 minutes in total are the rest marked "not re-checked". List generation stops early once passing items reach twice the number of item types per batch.
- **Why scans used to hit rate limits immediately (before v0.6)**: the program claimed to be Chrome when calling Steam Community, and Steam answers almost every request that claims to be a browser without other browser traits with 429 (measured 2026-11-23: alternating requests from the same IP got 429 every time with a browser UA and 200 every time with this program's honest UA). It now identifies itself honestly to steamcommunity.com.
- The re-check count chosen on the market page is remembered (setting `scan_limit`).
- **The program cannot tell whether your listings have sold.** Steam's sale history requires login, and listing or delisting changes the asset id, so public data cannot follow items. The listing monitor reports only what public data can establish: undercutting, items back in inventory, recent market volume. Enter sales from "My Market History".
- Wishlist import needs "Game details" set to public in Steam privacy settings; up to 60 games per import, click again for more.
- Historical lows and price charts come from IsThereAnyDeal (Steam CN, verified 2026-11); without a key only the program's own daily records are shown, starting from the day the game was added.
- The positive-rate API (appreviews) redirects to the Steam home page on some networks; then only the total review count is shown.
- The sale calendar ships with Valve's announced Winter Sale 2026 and Spring/Summer Sales 2027; add later events yourself. "Latest start" = sale start − trade protection − 2 days of preparation.
- Price snapshots and historical lows update daily and player counts hourly, only while the app runs (closing the window is fine; ⌘Q stops them).
- The market baseline is fixed as: BUFF · high liquidity · ¥30–300 · the 50 items with the lowest SkinPan ratio, median. It is not re-checked on Steam (per-item re-checks get interrupted by rate limits, making the sample size jump), so its absolute value is optimistic and only the trend matters; the "my filter" line is the Steam-checked ratio you can actually get.
- Item track record needs at least 2 items received; items that average more than 5% below planned proceeds or leave 10%+ unsold are down-weighted (sorted later, not removed).

## How the wishlist works

| Feature | Data | Frequency |
|---|---|---|
| Price, discount | Steam store | Recorded daily while the app is open; immediately on "Refresh prices and lows" |
| Historical low, price chart | IsThereAnyDeal (Steam CN) | Daily, cached 1 day |
| Discount alerts | Price snapshots | One alert per discount, reset when back to full price |
| Discount end time | ITAD (key required) | Shown as "ends 12-07 13:00 · 14 days left" (local time zone), red under 24 hours; one request for the whole wishlist, daily, re-queried on new discounts or when the time passes |
| Target / historical-low alerts | Price + low | Checked after each price update, alert once, reset when the price rises again |
| Player count | Steam public API | Hourly, 30-day chart in details |
| Top-up advice | Sale calendar + trade protection + guadao index + wishlist shortfall | Computed when Overview or Wishlist opens |
| Purchased | Price paid and the guadao ratio at the time | Cash cost = paid × ratio, defaulting to the latest batch's actual ratio |

- Trade protection is estimated as confirm-receipt time + 7 days (slightly later than the per-trade "protected until" in Steam's trade history, i.e. conservative).
- **CS2 receipt is entered by hand**: measured 2026-11-23, Steam does not show CS2 items under trade protection to logged-out visitors; both `730/2` and `730/16` in the public inventory show 0 items. The program reads only public data, so it cannot count arrivals during the 7-day protection. The receipt page pre-fills "quantity bought"; correct the rows that did not arrive using your Steam trade history. When protection ends and you move to listing, the program reads the inventory once, warns on mismatches and can update from inventory in one click.
- Once a purchase is recorded a batch cannot be "cancelled" (the spending would vanish from stats); to stop tracking, use "End this batch early": purchases still count, proceeds count only recorded sales.
- If earlier batches still have unsold items with the same name, the UI warns that they may be counted as this batch's items once delisted back to inventory.
- **Parallel batches** (v0.11): start the next batch while one waits for trade protection, and switch with the bar at the top of "Current batch". To keep inventory counts correct, the same item never appears in two batches (excluded automatically when generating lists; only one TF2-key batch at a time); list generation shows how much from other batches has not paid out yet.
- **CSQAQ data** (v0.15, recommended): after entering a free csqaq.com ApiToken in settings (and allowlisting your IP), weekly volatility and 30-day trends use real Steam price history; list generation adds Steam and BUFF 7-day changes for the 12 best-ratio items (cases included) and blocks items where BUFF crashed but Steam has not followed yet ("falling knife"); during protection, holdings are valued at current prices every 3 hours, with one alert when a batch is 8%+ below plan. Steam item pages are no longer requested (they get rate-limited and slow down listing).
- **Historical backtest** (v0.16, needs a CSQAQ token): click "Fetch historical prices" on the Ledger page (about an hour, only once, can stop and resume) to replay, with about 650 items' BUFF / Steam daily prices over the past year, "pick items each day by some ranking; what are the proceeds 8 days later", comparing ratio-only, risk-adjusted, following / contrarian 7-day trend, relative to market, and minus Steam lag. The criteria are pre-registered (the primary strategy "risk-adjusted · balanced" must meet all six); only then does a "switch to risk-adjusted ranking" button appear. Default stays ratio-only.
- **Real profit/loss** (v0.14): besides "ratio of sold part · saved", Overview shows the "all-cash ratio" and unsold cost when items are unsold or not received; each batch in the ledger shows the "all" ratio and a timeline (steps back, extra purchases, unlock extensions). Completing a batch asks whether to add the proceeds to the wallet balance.
- **Back to previous step** (v0.11): every step has "← back to previous step" in the top right; entered quantities, prices and listing prices are kept. Order → pick items voids the batch and is only allowed before any purchase is recorded (the list goes back to the pick page); list → protection if protection has not ended, otherwise → receive; after stepping back and re-confirming receipt, protection still counts from the first confirmation instead of restarting 7 days; cannot go back to mobile confirm after saving sales; completed batches cannot step back.
- Wishlist games whose price the store did not return this time show "price unknown" instead of ¥0; "guadao savings" counts only games with a guadao ratio entered (bought with guadao balance).

## Logs and diagnostics

- The run log is `data/logs/guadao.log` (2 MB rotation, up to 5 files): every API request (host + path, status, duration, retries and rate-limit waits), filter stats for every scan (candidates, how many each condition removed, re-check successes / skips, whether the guadao index recorded a point and why), shopping list results, background jobs, notifications, UI errors and full stack traces.
- View → View log opens the log folder; Setup & settings → Logs and diagnostics shows recent log lines and **exports a diagnostics bundle** (zip: log + redacted settings + version + table row counts and recent index/batch records, in `data/exports/`).
- Everything is redacted before writing: URL query strings removed, page tokens and ITAD keys (and any hex string of 32+ characters) replaced, Steam IDs reduced to the last 4 digits. The bundle does not include the ledger database.
- `data/app.log` is still kept: the native shell's startup output, useful when the server fails to start.

## Event calendar and guadao cycles (v0.7)

- The calendar holds Steam sales, CS2 Majors, big CS2 updates, holidays and so on. Each event type has a **risk window**: 5 days before a sale until it ends (everyone sells items for balance, pushing Steam prices down), 7 days before and after a Major (sticker capsules, volatile prices), 7 days after a big update, 2 days before a holiday until it ends. Editable per event.
- Built-in dates (verified 2026-11-23): Winter Sale 2026-12-17 → 2027-01-04, Spring Sale 03-18 → 03-25, Summer Sale 06-24 → 07-08 (announced by Valve, starting 10:00 Pacific); PGL Major Singapore 2026-11-24 → 12-13; Major Buenos Aires 2027-05-31 → 06-20, Shanghai 2027-11-22 → 12-12; Chinese New Year 2027 (estimated).
- Sale start times are stored as 10:00 Pacific per Valve's habit and shown in **your computer's time zone** (set automatically by macOS from your location), following that day's DST rules.
- The "events and guadao cycles" board on Overview and Market shows risk windows for the next 120 days, the current batch's buy / protection / sell periods and recommended start dates (selling day outside every risk window; darker means it still makes the next sale). If starting today would mean selling inside a risk window, the shopping list says so at the top.

## Historical-low forecast and reviews

- Next expected low: from ITAD price history, find discounts that reached near the low of the time (at most 105% of it), and compute for each past sale how often it hit the low; the first upcoming sale with ≥ 50% is the forecast (≥ 75% marked "high"). Otherwise extrapolate from historical intervals (marked "low"). No forecast with less than a year of history or too few events. For reference only.
- Reviews: Steam's review API redirects to the home page on some networks; then the Steam positive rate from ITAD is used (ITAD key required), rated with Steam's official tiers: Overwhelmingly Positive (≥95%, ≥500 reviews), Very Positive, Positive, Mostly Positive, Mixed, Mostly Negative, Negative, Very Negative, Overwhelmingly Negative, Not enough reviews (<10).
- "Store page" in details opens `steam://store/<appid>` in the Steam client (launching it if needed); without Steam installed, the web page opens.

## Price history and volume pre-filter (v0.8, phase 3a)

- **Volume pre-filter**: SkinPan's trading activity is on the same scale as Steam 24h volume (20 items measured, about 0.5–1.6×). Items below half the "Steam 24h volume threshold" are no longer re-checked on Steam, saving about 40% of requests. For items that could not be re-checked, volume uses SkinPan activity (previously ×3, which overestimated).
- **Early stop when generating lists**: stop re-checking once the obtainable proceeds of passing items (each at 1/4 of daily volume) reach 1.5× the target and at least 2 × item types per batch.
- **Item price history**: Steam item pages (no login) embed the full public price history — USD median sale price and sale count, daily since 2014 and hourly for recent days. The program fetches it slowly in the background:
  - candidate pool = top 40 items re-checked in the last 14 days within the ratio range + items bought in the ledger;
  - item pages are rate-limited far more strictly than the price API (locked after 5–6 pages in a row), so at least 1 minute between pages, a 30-minute pause on rate limiting, doubling on repeats (up to 6 hours); each item updated at most weekly;
  - the market page shows progress; scan results gain **weekly volatility** (std. dev. of 7-day changes over 90 days) and **30-day** trend. Phase 3a only displays them; they do not affect ranking.
- **Price snapshots**: every re-check stores CNY prices in `item_prices` for later trend estimates.
- **Ledger "Steam market over the same period"**: the trade-protection loss card shows how these items moved on Steam during the same period, separating "the market fell" from "listing price / timing problems".

## Item selection backtest (v0.9, phase 3b prep)

- An hourly background SkinPan snapshot (2 pages of your filter + 1 page of the market baseline, about 200 items after de-duplication): third-party price, Steam price and proceeds, ratio, volume, 7-day trend and the 7-day volatility derived from it. **Steam is not touched**, so no rate limits. When SkinPan is busy it retries after 15 minutes instead of recording "0 items".
- Snapshots live in a separate `data/snapshots.db` and are **not included in automatic backups** (losing it only means less backtest data). On the first run each day: data older than 2 days is reduced to every 6 hours, older than 90 days to daily, then the file is compacted. The backtest uses only one decision time per day, so downsampling does not affect results.
- "Item selection backtest" on the Ledger page replays "pick items by some ranking that day; what are the actual proceeds 8 days later (7 days protection + 1 day selling)", comparing the current ranking (ratio only) with 5 risk-adjusted rankings (effective ratio = ratio ÷ (1 + expected change − k × 7-day volatility), k = 0.5 / 1 / 1.5, plus following and contrarian 7-day trend). Needs at least 22 days (14 decision days + 8 days to see results); 36+ days is more reliable.
- **Decision time**: the first snapshot of each day. Candidates are only items in that snapshot that pass your current platform, price range, ratio, volume and 7-day drop filters; the sale uses the first priced record after 8 days (day 9 at the latest). Each item is weighted by a nominal $50 investment, capped at 1/4 of daily volume.
- **Survivorship bias**: snapshots only keep the top 200 by ratio. Items that passed the filter at decision time but are missing from the snapshot at sell time are priced individually via SkinPan name search (in decision-time ratio order, at most one item per 15 minutes, until day 9). For those still not found: if the sell-time list was full and the price was not at the range edge, it is known to be worse than #200 (estimated at #200 minus 10%); otherwise the reason is unknown (estimated at proceeds −10%). Items that joined the list after the decision time do not affect results.
- **What counts as "better"**: only the pre-specified primary strategy "balanced (k=1)" is judged (picking the best of 5 would produce false positives). Holding periods of adjacent decision days overlap by 7/8 days, so a block bootstrap with 8-day blocks gives the 90% confidence interval of the ratio difference "primary − current". It counts as better only if the whole interval is below 0, both the first 2/3 and the last 1/3 are better, the conclusion holds with untracked items at 0/10/20%, and losses of 5%+ do not become noticeably more frequent. If fewer than 95% of picked items have real sale prices, the result is "reference only". The table also shows the "worst 10%" (tail risk), and the conclusion names both the "best ratio" and the "fewest losses" strategy so you can weigh them yourself.
- **The backtest only advises; it never changes item selection by itself**: when a strategy is judged better you are told, and it is enabled only with your approval. Results are cached per latest snapshot and shown directly on the Ledger page.
- The scan "weekly volatility" column uses Steam price history when available (last 90 days), otherwise an estimate from SkinPan's 7-day trend.
- Steam item page price history is now a low-priority supplement: at most one page per 10 minutes, backing off from 2 hours after rate limiting, up to 24 hours (measured: still locked 25+ minutes after a lock).
- Why not use a Steam login cookie for price history: a cookie is a logged-in session (it can spend wallet balance), so leaking it is costly; and it only has the Steam side, not the BUFF history the backtest needs most.

## Backup and restore

- The app backs up `ledger.db` and `config.json` daily in the background to `data/backups/`, keeping up to 14 automatic backups; Setup & settings → Ledger backup can back up now, reveal in Finder, or restore any backup.
- Backups **do not include the ITAD key**; restoring keeps the key you have now.
- Before restoring, the current state is backed up automatically (type "auto before restore"), so a wrong restore can be undone. Restoring is blocked while background jobs run.
- The ledger is copied with SQLite's online backup API, so backups are consistent even while the app writes; restoring an older backup adds tables and columns introduced later.

## Tests

```bash
python3 -m unittest discover tests
```

## What to trade: CS2 skins / CS2 cases / TF2 keys (v0.10)

Choose in the top right of the Market page; one kind per batch.

| | CS2 skins | CS2 cases | TF2 keys |
|---|---|---|---|
| Candidates | SkinPan (your filter) | All cases in the item ID table (about 40), buy prices from BUFF / Youpin public APIs | Only one kind |
| Buy price | SkinPan, replaced with live platform prices when generating the list | Live platform prices | **Entered by you** (BUFF / Youpin TF2 prices need login), plus an overseas public reference price |
| Trade protection | 7 days, cannot list during it; not visible in public inventory | Same as skins | **None**: traded keys can be listed on arrival; public inventory (440) counts them automatically |
| Pitfalls | — | Each of Steam's two fee parts has a 0.01 minimum, so cheap cases lose a lot (¥0.61 nets only ¥0.49); items with a Steam price under ¥2 are hidden by default | Buy only on third-party platforms (keys from the Mann Co. store cannot be traded for 7 days); accounts without the mobile authenticator for 7 days may have trades held up to 15 days; ratio about 0.89 in 2026-11, worse than skins |

The guadao index, price history and backtests cover CS2 skins only. Dota 2 is not supported: since 2025-10-09 items on trade cooldown cannot be listed, there is no official statement on whether traded items get a cooldown, and there is no no-login bulk ratio data source.

**Bulk listing tool**: keep using Steam Economy Enhancer (MIT, runs only on Steam inventory / market / trade pages, connects only to steamcommunity.com). From Chrome 138 on, enable "Allow user scripts" (or developer mode) in Tampermonkey's extension details. Steam Inventory Helper is not recommended (it can read data and cookies on all sites, and was caught monitoring browsing history in 2017).

## License

[MIT](LICENSE)

---

<a id="chinese"></a>

# 挂刀助手 steam-guadao

把现金折价换成 Steam 钱包余额的半自动工具：程序负责查行情、算比例、生成购物清单、核对库存、提醒和记账；下单、收货、上架、手机确认这些涉及账号的操作由你来做，程序会给出提示并等你完成。

**安全边界**：程序只读取公开行情和你公开的 Steam 库存，**从不索取密码、令牌文件（maFile）、API Key 或平台 Cookie**，也不会替你下单、上架或确认。

需要 Python 3.10+，只用标准库，不用安装任何依赖。

## 快速开始

### 获取代码

```bash
git clone --recursive https://github.com/Alex-Xu-1/steam-guadao-helper.git
cd steam-guadao-helper
```

`--recursive` 会一起下载子模块 `vendor/steam-hangdao-calc`。已经克隆过、没带这个参数的话，在项目文件夹里运行：

```bash
git submodule update --init
```

子模块是可选的：只有备用的选饰品引擎（`--engine hangdao`）会用到，其他功能都不需要它。

### 安装 App

第一次使用先安装 App（之后每次更新代码也重新运行一次）：

```bash
bash scripts/build_mac_app.sh
```

它会编译一个**原生 Mac App** 并安装到“应用程序”文件夹（/Applications 可写时装到那里，否则装到 ~/Applications）。之后可以从启动台、访达的“应用程序”或 Spotlight 打开 **挂刀助手**。窗口是系统自带的 WebKit 窗口，程序坞里有它自己的图标；在图标上右键 → 选项 → **在程序坞中保留**，以后一键打开。左侧有六个页面：

| 页面 | 做什么 |
|---|---|
| 总览 | 当前批次进度、保护期倒计时、累计花费和省下的钱、市场比例走势（市场基准）、**活动与挂刀周期看板** |
| 当前批次 | 一步一步的向导，每一步标明“自动”或“需要你操作”，附带按钮和说明；**可以几批同时进行**（顶部切换条），每一步都能**回到上一步** |
| 行情 | 挂刀指数走势图（7 天 / 30 天 / 90 天 / 全部），可切换**市场基准**（固定样本，不随设置跳变）和**我的筛选**；扫描当前比例好的饰品，可以勾选后直接开新批次，或者拉黑 |
| 愿望单 | 国区现价、**史低**、**价格曲线**（SteamDB 式：区间按钮、拖选放大、悬停看当时价格和当时史低、阶梯下降的史低线）、**预计下次史低**、在线人数、**评测分级（好评如潮/特别好评…）**；商店页用 Steam 客户端打开；目标价 / 史低 / 打折提醒；**活动日历**（Steam 大促按太平洋时间 10:00 换成本机时区，另有 CS2 Major、长假等风险期）和“什么时候开始倒余额”的建议（含当前这批能否在大促前到账、**购买顺序建议**）；按现价或按大促预估（史低）一键开一批；记录已购买游戏折算成现金实际花了多少 |
| 账本 | 所有批次和明细；**交易保护期损耗**（计划到手 vs 实际到手）；**饰品战绩**；一键导出带公式的 Excel 和 CSV |
| 准备与设置 | 首次准备清单、Steam 个人资料链接、选饰品条件、比例到价提醒、饰品黑名单、**账本备份与恢复**、**日志与诊断包** |

- 页面里的 Steam / BUFF / 悠悠链接会在你**平时用的浏览器**里打开，因为你在那里登录了 Steam、装了 Steam Economy Enhancer。
- **关掉窗口不会退出**：App 留在程序坞里继续在后台运行，按时提醒保护期解锁、挂单变化、愿望单降价，每小时记一次市场基准指数、每天自动备份一次账本。点程序坞图标（或菜单“窗口 → 显示主窗口”⌘0）重新打开窗口；按 **⌘Q** 才是完全退出，后台服务一起结束。进度都保存在 `data/ledger.db`。
- 菜单“显示”里有：重新载入（⌘R）、重新启动后台服务（⌘⇧R）、打开数据文件夹、查看日志。后台服务意外退出时，窗口里会出现“重新启动服务”按钮。
- 更新代码并重新安装后打开 App，会自动请旧版本的后台服务退出，不会连到旧代码上。
- App 只是一个外壳，代码仍然在项目文件夹里运行。**移动项目文件夹后**，重新运行一次 `bash scripts/build_mac_app.sh`。
- 编译原生 App 需要 Xcode 或命令行工具里的 `swiftc`（`xcode-select --install`）。没有时脚本会自动退回旧方式：用 Chrome 独立窗口打开，这种方式下程序坞里没有单独的图标，关掉窗口约 3 分钟后后台退出。
- 第一次打开如果 macOS 提示“无法验证开发者”，在访达里右键 App → 打开。
- 也可以在终端运行 `python3 -m guadao` 打开图形界面（Chrome 窗口方式）。
- 原生外壳的源码是 `scripts/macos/GuadaoApp.swift`。

## 一批的完整流程

| 步骤 | 谁来做 | 程序做什么 |
|---|---|---|
| 1 定目标余额 | 你 | 输入目标金额，自动加 8% 余量 |
| 2 选饰品 | **自动** | 从 SkinPan 取 BUFF 高流动性候选（跳过黑名单）→ 用 Steam 人民币实时价复核（取最低挂单价和 24h 成交中位价中较低的一个）→ 按比例、成交量、价格区间筛选 → 按以前的**战绩**把常亏的饰品往后排 → **按比例从好到差装满目标**（v0.12）：每种件数不超过 Steam 日成交量的 1/4（v0.13.2：成交量按“今天”和“最近几次复核的中位数”取小；日成交不到 30 的最多 3 件；清单里有“预计卖完”列，超过 1 天标红），每种最多投入“目标 × 余量 × max(1.6 / 种类数, 35%)”，种类数是上限、买够了就不再加；清单里每行写明为什么选、到了哪个上限，下面可以展开“看看没选的”（比例靠前但没进清单的饰品和原因：单件太贵、已凑够目标、在别的批次里、黑名单），一键加入；**风险护栏**（v0.13）：周波动超过 10%、或 7 天内涨了 15% 以上的饰品不选（刚冲高的价格会让比例显得虚好），上限可在“准备与设置”里改；清单里多一列“风险调整比例”（比例 ÷ (1 − 周波动)，只用来对比，排序仍按比例，等回测有结论再决定） → 单价换成买入平台（BUFF 或悠悠）的实时在售最低价并重算比例。一批凑不满目标时给出**分几批、每批多少、大约多少天**的建议 |
| 3 下单 | 你 | 逐个打开 BUFF 商品页（附悠悠有品比价链接），可随时刷新买入平台的实时价，记录实际件数和单价 |
| 4 收货 | 你 + 自动核对 | 提示你在 Steam 接受报价；对比下单前后的公开库存，自动确认收到几件 |
| 5 保护期 | **自动** | 计算可出售时间，生成日历提醒（.ics），到期发系统通知 |
| 6 上架 | 你 + 自动定价 | 拉 Steam 实时价给出建议挂单价和预期到手；打开库存页，你用 Steam Economy Enhancer 批量上架；武器箱、印花、TF2 钥匙这类“常规物品”可以直接用 Steam 官方批量上架页 |
| 7 手机确认 | 你 | 提示核对后全部确认 |
| 8 记录成交 | 你 + 自动监控 | **挂单监控**每 30 分钟检查一次：挂单是否被压价、饰品是否回到库存，有变化发通知，可以直接改挂单价；你对照市场历史填写成交，程序按 Steam 手续费规则算出到手金额和实际比例，导出账本。表现不好的饰品会建议加入黑名单 |

## 命令行（备用）

图形界面和命令行共用同一套业务逻辑（`guadao/flow.py`）和同一个账本。

```bash
python3 -m guadao init                 # 首次准备
python3 -m guadao batch                # 开始一批，或从断点继续；随时输入 q 退出
python3 -m guadao scan                 # 只看行情
python3 -m guadao status               # 各批次进度、保护期倒计时
python3 -m guadao report               # 累计统计 + 历次扫描的市场比例 + 导出账本
python3 -m guadao export               # 导出 Excel（带公式）和 CSV 账本
python3 -m guadao links                # 常用链接
python3 -m guadao watch --below 0.78   # 定时任务用：比例到价发系统通知
python3 -m guadao batch --engine hangdao   # 用开源 steam-hangdao-calc 选饰品（更保守）
```

## 账本

- 程序自动记录到 `data/ledger.db`，每批完成时和点“导出”时写到 `data/exports/`：
  - `账本.xlsx`：三张表。“明细”里的买入总额、实际比例、相当于省下都是公式；“批次”用 SUMIF 汇总明细；“汇总”统计所有已完成批次。改了明细里的数字，其他表会自动重算
  - `ledger.csv`：每批每种饰品一行，含计划价、实际买入价、收货时间、可出售时间、挂单价、成交单价、到手额、实际比例
  - `batches.csv`：每批一行的汇总
- 不用程序也可以手动记：复制 `templates/ledger_template.csv`，用 Excel 或 Numbers 打开。

## 整合的开源项目

| 项目 | 用在哪 | 方式 |
|---|---|---|
| [Steam Economy Enhancer](https://github.com/Nuklon/Steam-Economy-Enhancer)（MIT） | 第 6 步批量上架 | 浏览器油猴脚本，[一键安装](https://raw.githubusercontent.com/Nuklon/Steam-Economy-Enhancer/master/code.user.js) |
| [steam-hangdao-calc](https://github.com/skysskkyy/steam-hangdao-calc)（MIT） | 第 2 步可选引擎 | `vendor/` 子模块，`--engine hangdao` 调用其行情与推荐模块；不调用它的 BUFF 登录和读取 Chrome Cookie 功能 |
| [cs2-marketplace-ids](https://github.com/ModestSerhat/cs2-marketplace-ids) | 直接打开 BUFF / 悠悠商品页 | 公开数据，缓存 7 天 |
| [SkinPan](https://skinpan.com/zh/steam-balance) | 第 2 步候选来源 | 公开接口 |
| BUFF 商品信息接口 | 第 2、3 步实时价（买入平台选 BUFF 时） | BUFF 网页自己用的公开接口，不带登录信息，每 2.5 秒最多一次 |
| 悠悠有品商品列表接口 | 第 2、3 步实时价（买入平台选悠悠时） | 悠悠网页商品页自己用的公开接口（`GetCsGoPagedList`），不带登录信息，取 `MinPrice` 在售最低价，每 2.5 秒最多一次。C5 没有找到免登录接口，选 C5 时不查实时价 |
| Steam 商店接口 | 愿望单 | 商店搜索、国区价格、公开愿望单（IWishlistService）、在线人数（GetNumberOfCurrentPlayers）、评测 |
| [IsThereAnyDeal API](https://github.com/IsThereAnyDeal/API) | 愿望单史低、价格曲线 | 可选。需要免费注册的 API Key，在“准备与设置”里填写；Key 只存在本机、只放在请求头里发给 api.isthereanydeal.com，界面上只显示末 4 位 |

刻意没有整合的：Steamauto 自动收货、steamguard-cli / ASF 自动确认、任何需要令牌文件或 Cookie 的工具。原因见 [挂刀充值手册](docs/挂刀充值手册.html)（[English](docs/guadao-top-up-manual-en.html)；下载后用浏览器打开）。

## 定时提醒（可选）

比例到价时发通知，例如每 2 小时扫描一次：

```bash
crontab -e
# 加入一行（路径按你的实际情况修改）：
0 */2 * * * cd ~/steam-guadao-helper && /usr/bin/python3 -m guadao watch --below 0.78 >> data/watch.log 2>&1
```

## 已知限制

- SkinPan 的第三方价格是美元换算的，和 BUFF 实时价会有偏差；下单时以平台显示的价格为准，程序会按你输入的实际价格重新计算比例。
- Steam 价格接口每分钟只允许约 20 次请求，复核 25 件大约需要 1.5 分钟。被限流（429）时会冷却 60 / 120 / 180 秒后继续，进度条显示倒计时；第 4 次还被限流、或整次复核超过 10 分钟，剩下的才标“未复核”。生成购物清单时，通过筛选的饰品凑够每批种类数的 2 倍就提前结束。
- **v0.6 之前“一扫描就限流”的真正原因**：程序请求 Steam 社区时自称 Chrome 浏览器，而 Steam 对“自称浏览器、却没有浏览器其他特征”的请求几乎每次都回 429（2026-11-23 实测：同一 IP 交替请求，浏览器 UA 全是 429，如实说明是本程序的 UA 全是 200）。现在对 steamcommunity.com 如实报身份。
- 行情页选的复核件数会记住（设置项 `scan_limit`）。
- **程序无法判断你的挂单是否已经卖出。** Steam 的成交记录只有登录后才能看到，而饰品上架、下架都会换新的 asset id，公开数据追踪不到。挂单监控只报告公开数据能确定的事：是否被压价、是否回到库存、市场最近的成交量。成交件数请对照“我的市场历史”填写。
- 愿望单导入需要 Steam 隐私设置里“游戏详情”为公开；每次最多导入 60 个，超出的再点一次即可。
- 史低和价格曲线来自 IsThereAnyDeal（Steam 国区，2026-11 实测可用）；没有 Key 时只显示程序自己每天记录的价格，曲线从添加游戏那天开始积累。
- 好评率接口（appreviews）在部分网络下会跳回 Steam 首页，这时只显示评测总数。
- 大促日历内置 Valve 已公布的 2026 冬促、2027 春促和夏促日期；之后的活动需要自己添加。“最晚开始倒余额”= 大促开始 − 交易保护期 − 2 天准备。
- 价格快照和史低每天更新一次、在线人数每小时记一次，都只在 App 运行时进行（关掉窗口不影响，⌘Q 退出后停止）。
- 市场基准指数的口径固定为：BUFF · 高流动性 · ¥30–300 · SkinPan 比例最低的 50 件，取中位数。它不做 Steam 复核（逐件复核会被限流打断，样本数忽多忽少），绝对值偏乐观，只用来看趋势；“我的筛选”那条线才是 Steam 复核过的、你实际能买到的比例。
- 饰品战绩至少要收到 2 件才评价；平均少到手超过 5% 或一成以上没卖出就降权（排到后面，不删除）。

## 愿望单是怎么工作的

| 功能 | 数据 | 频率 |
|---|---|---|
| 现价、折扣 | Steam 商店 | App 开着时每天自动记一次；点“刷新价格和史低”时立即更新 |
| 史低、价格曲线 | IsThereAnyDeal（Steam 国区） | 每天一次，缓存 1 天 |
| 打折提醒 | 现价快照 | 同一次折扣只提醒一次，恢复原价后重置 |
| 折扣结束时间 | ITAD（需要 Key） | 愿望单和详情里显示“12-07 13:00 结束 · 还剩 14 天”（本机时区），不到 24 小时标红；整个愿望单一次请求，每天查一次，新打折或时间过了时重查 |
| 目标价 / 史低提醒 | 现价 + 史低 | 每次价格更新后检查，到价提醒一次，价格回升后重置 |
| 在线人数 | Steam 公开接口 | 每小时一次，详情页画 30 天曲线 |
| 倒余额建议 | 大促日历 + 交易保护期 + 挂刀指数 + 愿望单缺口 | 打开总览或愿望单时计算 |
| 已购买 | 你填写的支付价和当时的挂刀比例 | 折算现金 = 支付 × 比例，默认用最近一批的实际比例 |
- 交易保护期按确认收货的时刻加 7 天估算（比 Steam 交易记录里每笔的“交易保护将持续至”稍晚，偏保守）。
- **CS2 收货要手动填**：2026-11-23 实测，Steam 不向未登录的访问者显示交易保护中的 CS2 物品，公开库存的 `730/2` 和 `730/16` 都是 0 件。程序只读公开数据，所以保护期 7 天内数不出收到几件——收货页默认按“买了几件”填好，你对照 Steam 交易记录改没到的那几行。保护期结束、进入上架时，程序自动读一次库存核对，不一致会提示并可以一键按库存更新。
- 批次一旦记录了买入就不能“取消”（否则支出会从统计里消失）；不想继续跟踪时用“提前结束本批”：买入支出照常计入，到手只算已记录的成交。
- 以前的批次里还有同名饰品没卖出时，界面会提示：它们下架回到库存后可能被算成本批的饰品。
- **几批同时进行**（v0.11）：一批在等保护期时可以直接开下一批，“当前批次”顶部的切换条可以在各批之间切换。为了不让库存件数互相算错，同一件饰品不会同时出现在两批里（生成清单时自动排除，TF2 钥匙同时只能有一批）；生成清单时会提示其他批次还有多少钱没到账。
- **CSQAQ 数据**（v0.15，建议填）：在“准备与设置”填上 csqaq.com 的免费 ApiToken（并把本机 IP 加进白名单）后，周波动和 30 天走势用 Steam 真实历史价；生成清单时给比例最好的 12 件补上 Steam 和 BUFF 的 7 日涨跌（武器箱也有），BUFF 先暴跌、Steam 还没跟上的饰品会被拦下（“接飞刀”）；保护期里每 3 小时按现价估一次值，某批比计划少 8% 以上提醒一次。不再请求 Steam 饰品页（会被限流，也会拖慢上架）。
- **历史回测**（v0.16，需要 CSQAQ 令牌）：在“账本”点“拉取历史价”（约 1 小时、只需一次，可随时停、下次接着拉），用约 650 件饰品过去一年的 BUFF / Steam 日价回放“每天按某种排序挑饰品，8 天后实际到手多少”，比较只看比例、风险调整、跟随 / 反向 7 日走势、相对大盘、扣掉 Steam 滞后。判定标准事先定好（主策略“风险调整 · 平衡”六条全部满足才算通过）；通过后才会出现“改用风险调整排序”按钮，默认仍只看比例。
- **真实盈亏**（v0.14）：总览除了“已卖部分比例 · 省下”，还会在有没卖掉 / 没到货的物品时显示“全部现金比例”和未卖出成本；账本每批也显示“全部”比例，并有一条时间线（回到上一步、补买、解锁时间顺延等）。批次完成时会问要不要把到手加到钱包余额。
- **回到上一步**（v0.11）：每一步右上角都有“← 回到上一步”，已填的件数、单价、挂单价都保留。下单 → 选饰品等于作废本批，只能在还没记录买入时用（清单会带回选饰品页）；上架 → 保护期还没结束就回保护期，已结束就回收货；回退后重新确认收货，保护期仍按第一次确认的时间算，不会从头再等 7 天；保存过成交后不能回到手机确认；完成的批次不能回退。
- 愿望单里商店这次没查到价格的游戏显示为“价格未知”，不会被记成 ¥0；“挂刀省下”只统计填了挂刀比例（用挂刀余额买）的游戏。

## 日志与诊断

- 运行日志在 `data/logs/guadao.log`（2 MB 滚动，最多 5 个文件）：每个接口请求（主机+路径、状态码、耗时、重试和限流等待）、每次扫描的筛选统计（候选多少件、各条件筛掉多少、复核成功/未复核多少、挂刀指数是否记点及原因）、购物清单结果、后台任务、通知、界面里的报错和完整的出错堆栈。
- 菜单“显示 → 查看日志”打开日志文件夹；“准备与设置 → 日志与诊断”可以查看最近日志、**导出诊断包**（zip：日志 + 去掉隐私的设置 + 版本 + 各表行数和最近的指数/批次记录，放在 `data/exports/`）。
- 写入前统一脱敏：网址去掉查询参数，页面令牌、ITAD Key（以及任何 32 位以上十六进制串）替换掉，Steam ID 只留末 4 位。诊断包不含账本数据库本身。
- `data/app.log` 仍保留，是原生外壳记下的启动输出，后台服务没能启动时看它。

## 活动日历与挂刀周期（v0.7）

- 日历里有 Steam 大促、CS2 Major、CS2 大更新、长假等。每种活动有**风险期**：大促前 5 天到结束（大家卖饰品换余额，Steam 价被压低）、Major 前后各 7 天（贴纸胶囊上市，价格波动大）、大更新后 7 天、长假前 2 天到结束。可以按活动单独修改。
- 内置日期（2026-11-23 核实）：冬促 2026-12-17 → 2027-01-04、春促 03-18 → 03-25、夏促 06-24 → 07-08（Valve 已公布，太平洋时间 10:00 开始）；PGL Major 新加坡 2026-11-24 → 12-13；Major 布宜诺斯艾利斯 2027-05-31 → 06-20、上海 2027-11-22 → 12-12；春节 2027（预计）。
- 大促开始时刻按 Valve 惯例存为太平洋时间 10:00，界面按**你电脑的时区**（macOS 按位置自动设置）显示，并按当天的夏令时规则换算。
- 总览和行情页的“活动与挂刀周期”看板：未来 120 天的风险期、当前批次的买入/保护期/卖出时间段、推荐的开始日期（卖出日避开所有风险期；深色表示还能赶上下一个大促）。生成购物清单时，如果今天开始会在风险期里卖出，清单顶部会提示。

## 史低预估与评测

- 预计下次史低：从 ITAD 价格历史里找出当时打到史低附近（不高于当时史低的 105%）的打折，看往年各个大促里打到史低的比例；比例 ≥ 50% 的第一个即将到来的大促就是预测（≥ 75% 标“高”）。都不够时按历史间隔外推（标“低”）。历史不到 1 年或次数太少时不预测。只是参考。
- 评测：Steam 自己的评测接口在部分网络下会跳回首页，这时改用 ITAD 提供的 Steam 好评率（需要 ITAD Key），按 Steam 官方规则分级：好评如潮（≥95%，≥500 篇）、特别好评、好评、多半好评、褒贬不一、多半差评、差评、特别差评、差评如潮、评测数量不足（<10 篇）。
- 详情里的“商店页”用 `steam://store/<appid>` 在 Steam 客户端里打开（客户端没开会自动启动）；没装 Steam 时打开网页。

## 价格历史与成交量预筛（v0.8，阶段 3a）

- **成交量预筛**：SkinPan 的成交活跃度和 Steam 24h 成交量基本同一量级（实测 20 件，约 0.5–1.6 倍）。活跃度低于“Steam 24h 成交量门槛”一半的饰品不再请求 Steam 复核，省下约四成请求。没能复核的饰品，成交量按 SkinPan 活跃度算（以前乘 3，会高估）。
- **生成清单时提前停止**：通过筛选的饰品可买的到手额（每件按日成交量的 1/4 算）凑够目标的 1.5 倍、且至少每批种类数 ×2 件，就停止复核。
- **饰品价格历史**：Steam 饰品页（不登录）内嵌了完整的公开价格历史——美元成交中位价和成交笔数，2014 年起按天，最近几天按小时。程序在后台慢慢取：
  - 候选池 = 最近 14 天复核过、比例在区间里的前 40 件 + 账本里买过的饰品；
  - 饰品页的限流比价格接口严得多（连续 5–6 页就会被锁），所以两页之间至少隔 1 分钟，被限流就暂停 30 分钟、再限流翻倍（最多 6 小时）；每件最多每周更新一次；
  - 行情页显示进度；扫描结果多两列：**周波动**（近 90 天每 7 天涨跌的标准差）和 **30 天**走势。阶段 3a 只展示，不参与排序。
- **价格快照**：每次复核把人民币价格记进 `item_prices`，以后估计走势用。
- **账本“同期 Steam 市场”**：交易保护期损耗卡片里，每批旁边显示这些饰品在 Steam 上同期的涨跌，用来区分“市场跌了”和“挂单价/时机的问题”。

## 选饰品回测（v0.9，阶段 3b 准备）

- 后台每小时记一次 SkinPan 快照（你的筛选条件 2 页 + 市场基准 1 页，去重后约 200 件）：第三方价、Steam 价和到手、比例、成交量、7 天走势和由它算出的 7 天波动。**不碰 Steam**，没有限流问题。SkinPan 正忙时 15 分钟后重试，不会当成“0 件”。
- 快照存在单独的 `data/snapshots.db`，**不进自动备份**（丢了只是少些回测数据）。每天第一次运行时整理：2 天以前的降到每 6 小时一次，90 天以前的每天一次，然后收缩文件。回测每天只用一个决策时刻，降采样不影响结果。
- 账本页的“选饰品回测”：回放“那天按某种排序挑饰品，8 天后（7 天保护期 + 1 天卖出）实际到手多少”，比较现在的排序（只看比例）和 5 种风险调整排序（有效比例 = 比例 ÷ (1 + 预期涨跌 − k × 7 天波动)，k = 0.5 / 1 / 1.5，另有跟随和反向 7 天走势两种）。需要至少积累 22 天（14 个决策日 + 8 天看结果），36 天以上更可靠。
- **决策时刻**：每天第一次快照。候选只用那一次快照里、按你现在的平台、价格区间、比例、成交量和 7 天跌幅筛过的饰品；卖出取 8 天之后第一条有价格的记录（最晚第 9 天）。每种饰品按名义投入 $50、最多日成交量 1/4 件加权。
- **幸存者偏差的处理**：快照只记比例最好的前 200 件。决策时刻通过筛选、却不在“卖出时刻那次快照”里的饰品，会用 SkinPan 的名字搜索单独查一次价格（按决策时的比例从好到差，每 15 分钟最多一件，第 9 天前都可以补查）。没查到的：卖出时刻的榜是满的、价格又不在区间边沿，就知道它比第 200 名差（按第 200 名再差 10% 估计）；否则原因不明（按到手 −10% 估计）。决策时刻之后才进榜的饰品不影响结果。
- **怎么判定“更好”**：只看事先指定的主策略“平衡（k=1）”（避免从 5 个里挑最好的造成假阳性）。相邻决策日的持有期重叠 7/8 天，所以用 8 天一块的块自助法算“主策略 − 现在的排序”比例差的 90% 置信区间；区间整体小于 0、前 2/3 和后 1/3 两段都更好、没跟踪到的按 0/10/20% 各算一遍结论不变、亏损 5% 以上的次数不明显变多，才算更好。选中饰品有真实卖出价的比例低于 95% 时只给“参考”。表里另有“差的 10%”（尾部风险），结论里同时给出“比例最好的”和“亏损最少的”，方便你自己权衡。
- **回测只是给出建议，不会自动改变选饰品的方式**：判定为更好时会提示，需要你批准后才启用。结果按最后一条快照缓存，账本页直接显示。
- 扫描结果的“周波动”列：有 Steam 价格历史时用它（近 90 天），否则用 SkinPan 近 7 天走势估计。
- Steam 饰品页的价格历史改为低优先级补充：每 10 分钟最多一页，被限流后 2 小时起退避、最长 24 小时（实测锁住后 25 分钟以上都没解）。
- 为什么不用 Steam 登录 Cookie 取价格历史：Cookie 等于已登录的会话（可以用钱包余额买东西），泄露风险高；而且它只有 Steam 一侧的价格，回测最需要的 BUFF 历史它也没有。

## 备份与恢复

- App 在后台每天自动备份一次 `ledger.db` 和 `config.json`，放在 `data/backups/`，自动备份最多保留 14 个；“准备与设置 → 账本备份”里可以立即备份、在访达中显示、从任一备份恢复。
- 备份里**不含 ITAD Key**；恢复时保留你现在填的 Key。
- 恢复前会自动再备份一次当前状态（类型显示为“恢复前自动”），恢复错了可以退回去。有后台任务在运行时不能恢复。
- 账本用 SQLite 自带的在线备份接口拷贝，App 正在写入时备份也是一致的；恢复较早版本的备份时，后来新增的表和列会自动补上。

## 测试

```bash
python3 -m unittest discover tests
```


## 倒什么：CS2 饰品 / CS2 武器箱 / TF2 钥匙（v0.10）

行情页右上角选择，一批只放一种。

| | CS2 饰品 | CS2 武器箱 | TF2 钥匙 |
|---|---|---|---|
| 候选 | SkinPan（你的筛选条件） | 饰品 ID 表里全部武器箱（约 40 个），买入价用 BUFF / 悠悠公开接口 | 只有一种 |
| 买入价 | SkinPan，生成清单时换成平台实时价 | 平台实时价 | **你填**（BUFF / 悠悠的 TF2 价格要登录才能查），另给海外公开参考价 |
| 交易保护 | 7 天，期间不能上架；公开库存看不到 | 同饰品 | **没有**：交易来的钥匙收到就能上架；公开库存（440）能自动数 |
| 坑 | — | Steam 手续费两部分各最低 1 分，便宜的箱子到手缩水很多（¥0.61 只到手 ¥0.49），默认不看 Steam 价低于 ¥2 的 | 只在第三方平台买（Mann Co. 商店买的 7 天不能交易）；没开手机令牌满 7 天的账号，交易可能被暂挂最多 15 天；2026-11 比例约 0.89，比饰品差 |

挂刀指数、价格历史、回测只统计 CS2 饰品。Dota 2 暂不支持：自 2025-10-09 起交易冷却中的物品不能上架，交易来的物品是否有冷却没有官方说明，也没有免登录的批量比例数据源。

**批量上架工具**：继续用 Steam Economy Enhancer（MIT 开源、只在 Steam 库存/市场/交易页运行、只连 steamcommunity.com）。Chrome 138 以后要在 Tampermonkey 的扩展详情里打开“允许用户脚本”（或开发者模式）。不建议用 Steam Inventory Helper（能读所有网站的数据和 Cookie，2017 年出过监控浏览记录的事）。

## 许可证

[MIT](LICENSE)
