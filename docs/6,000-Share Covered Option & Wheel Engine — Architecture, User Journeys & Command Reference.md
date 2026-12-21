# **6,000-Share Covered Option & Wheel Engine: Architecture, User Journeys & Command Reference**

**Document Version:** Consolidated Master Specification v1.2 — AQL Integration & Phased Implementation Plan Added (December 2026\)  
**Core Collateral Base:** 6,000 Low-Basis Shares — 1,500 shares each of MSFT (\$659,865), TSLA (\$523,755), AMZN (\$378,585), and NFLX (\$92,835) (\~\$1,655,040 Notional Base) \+ High-Basis Wheel Expansion Sleeves (ANET, ARM, NVDA, AVGO, LLY, GS)

# **1\. Strategic Goals & Target Outcomes**

The objective of this system is to manage a concentrated multi-ticker equity portfolio as an institutional-grade, risk-weighted volatility book—generating consistent, tax-efficient option income while eliminating emotional mid-trade decisions and continuously learning from empirical forecast errors.

## **Primary Goals**

* **Maximize Net After-Tax Cash Yield Without Forced Low-Basis Assignments:** Generate **11.4% to 12.6% annualized net pre-tax option gain** (\~12.0% midpoint, or \~\$198,650/yr pre-tax and \~\$125,100/yr / **7.56% net after-tax** spendable cash on the \$1.655M core book, plus \~\$5,880/yr from MSFT's 0.89% dividend \= **12.36% total pre-tax cash yield**), while enforcing a strict **Zero-Assignment Mandate** on decades-old low-basis taxable shares.  
* **Adapt Dynamically Across Market Volatility Regimes:** Automatically scale active contract utilization up during rich Variance Risk Premium (VRP) expansions and stand down or tighten option Deltas during compressed or negative VRP regimes (when realized stock jumps exceed option implied volatility).  
* **Self-Fund All Defensive Rescues:** Eliminate protective put drag (0% spent on put collars against a relative equity benchmark) and self-insure against violent right-tail rallies by withholding **25% of net option credits** into a dedicated **\$50,000 Buyback Escrow Reserve** (\~10–12 month Year-1 ramp; 100% cash distribution in Year 2+).  
* **Bifurcate Low-Basis Core Defense vs. High-Basis Expansion Wheel:** Reserve 100% of the \$50,000 Buyback Escrow strictly for low-basis core shares (MSFT, TSLA, AMZN, NFLX), while running newly funded high-basis expansion sleeves (ANET, ARM, NVDA, AVGO, LLY, GS) via **The Wheel**—allowing profitable call assignments (\$0 Escrow tapped) and flipping immediately into **0.25 Δ Cash-Secured Puts (CSPs)**.  
* **Institutionalize Mistake-Learning via Brier Score Feedback:** Log every entry Delta forecast against binary breach outcomes in SQLite, decomposing calibration error and automatically tightening ticker rules whenever empirical breach rates exceed 1.5× implied probability.  
* **Replace Manual Screen-Watching with Twice-Daily Intraday Precision:** Automate market scans one hour after NYSE open (**10:30 AM ET / 7:30 AM PT**) and one hour before close (**3:00 PM ET / 12:00 PM PT**), pushing pre-solved limit tickets and \#1 tax-optimal roll strikes directly to Discord.

# **2\. Functional, Tax & Quantitative Requirements**

## **2.1 Tax & Statutory Compliance Requirements**

1. **Low-Basis Capital Gains Protection (2026 Federal \+ Washington State Rules):**  
   * Realizing long-term capital gains above Washington's **\$290,000 annual standard deduction** incurs a **7.0% WA excise tax** (9.9% above \$1M) stacked atop the **23.8% Federal LTCG \+ NIIT rate** — a **30.8% to 33.7% irreversible tax bleed**.  
   * Defensive buyback losses realize **short-term capital losses** that offset short-term option premiums dollar-for-dollar at the **37.0% marginal rate**. The system must dynamically compare `Assignment Tax Penalty` against `After-Tax Buyback / Roll Cost` (including progressive YTD tracking of the \$290,000 WA deduction).  
2. **IRS Section 1092 Qualified Covered Call (QCC) Straddle Invariant:**  
   * Every new Covered Call entry and every defensive roll must satisfy **`DTE > 30`** (enforced at an operational floor of **`≥ 35 DTE`**) and **`Strike ≥ Current Spot`** (never rolling into an ITM strike) so defensive buyback losses are never deferred or recharacterized as long-term losses under IRS straddle rules.  
3. **IRS Form 8949 Effective Basis Persistence on Wheel Put Assignments:**  
   * Whenever a Cash-Secured Put assigns shares on a High-Basis Wheel sleeve, the system must automatically record `Effective Cost Basis = Put Strike − Put Credit Per Share` and persist that floor into `ticker_rules.effective_cost_basis`.

## **2.2 Portfolio Tranching, Hybrid DTE & Execution Friction Requirements**

5-year path-dependent VectorBT simulations proved that twice-daily intraday monitoring allows tightening mega-cap tenors to the 35-DTE QCC floor (\~13.4% faster theta decay) while preserving 42–49 DTE jump armor on gap-prone growth names:

| Ticker | Sleeve Policy | Shares / Notional | Tranche Slots (Active / Uncapped) | Target DTE | Max Entry Delta (Δ) | Min Green VRP Gate | Min Stagger | Corporate Event Rules |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| **MSFT** | Low-Basis Core | 1,500 (\$659.9k) | `[5, 5, 2] (12c / 300 sh)` | **35 DTE** | **0.20 Δ** | **≥ \+1.5 pts** | 10 cal days | Close ≤7d pre-earnings if ≥50% profit; mandatory Ex-Div pin check ≤4 trading days out |
| **TSLA** | Low-Basis Core | 1,500 (\$523.8k) | `[5, 5] (10c / 500 sh)` | **49 DTE** | **0.12 Δ** | **≥ \+3.0 pts** | 14 cal days | **Zero short calls held through earnings; block new STO ≤12d pre-earnings** |
| **AMZN** | Low-Basis Core | 1,500 (\$378.6k) | `[5, 5, 2] (12c / 300 sh)` | **35 DTE** | **0.18 Δ** | **≥ \+2.0 pts** | 10 cal days | Close ≤7d pre-earnings if ≥50% profit; block new STO ≤7d pre-earnings |
| **NFLX** | Low-Basis Core | 1,500 (\$92.8k) | `[5, 5] (10c / 500 sh)` | **42 DTE** | **0.16 Δ** | **≥ \+2.5 pts** | 14 cal days | **Zero short calls held through earnings; block new STO ≤12d pre-earnings** |
| **ANET** | High-Basis Wheel | 1,000 (\$189.6k) | `[4, 4] (8c / 200 sh)` | **42 DTE** | **0.20 Δ** | **≥ \+2.5 pts** | 14d (0d CSP) | Off-cycle Feb/May/Aug/Nov earnings; zero-hold earnings; \$0 Escrow draw |
| **ARM** | High-Basis Wheel | 1,000 (\$157.0k) | `[3, 3] (6c / 400 sh)` | **49 DTE** | **0.16 Δ** | **≥ \+3.5 pts** | 14d (0d CSP) | Off-cycle Feb/May/Aug/Nov earnings; 40% uncapped squeeze buffer; \$0 Escrow draw |

* **Execution Friction Standard:** Deduct **\$5.70 per contract per leg** (\$0.65 commission \+ \$0.05 exchange fee \+ \$5.00 / \$0.05-per-share slippage \= **\$11.40/contract** on 2-leg rolls; \$0 exit friction if expired worthless).  
* **Resting Profit Harvest:** Pair every Sell-to-Open (STO) call or put immediately with a resting **GTC Buy-to-Close limit order at 45% of initial credit** (55% profit captured).

### **2.2.1 Backtest-Driven Tier Sizing & Dynamic Escrow Scaling (portfolio\_manager.py)**

Contract allocation across tiers is no longer hardcoded. For any stock with `N = floor(Shares / 100)` coverable contracts, 5-year empirical backtesting extracts the **99th-Percentile 5-Day Rally Jump (`J_99,5d`)** and **Backtest Rescue Drag Ratio (`Buyback Debits / Gross Credits`)** to classify holdings into four quantitative templates:

| Backtest Regime Profile | Empirical Thresholds (J\_99,5d & Rescue Drag) | Optimal DTE | Max Active Coverage | Contract Split Formula (N Total Contracts) | Example Output |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **1\. Low-Jump Grinder** (*MSFT, AMZN, LLY, GS, XOM*) | `J_99,5d < 11%` and `Drag < 0.18` | **35 DTE** | **80%** (*20% uncapped*) | **3 Tiers:** Tier A \= `round(0.42 × M)`, Tier B \= `round(0.42 × M)`, Tier C \= `M − A − B` (*`M = floor(0.80 × N)`*) | 1,500 sh → `[5, 5, 2]` (300 sh uncapped) |
| **2\. Moderate-Gap Growth (Core)** (*NFLX, META low-basis*) | `11% ≤ J_99,5d < 18%`, `wheel_ok = 0` | **42 DTE** | **67%** (*33% uncapped*) | **2 Tiers:** Tier A \= `ceil(M/2)`, Tier B \= `floor(M/2)`, Tier C \= `0` (*`M = floor(0.67 × N)`*) | 1,500 sh → `[5, 5, 0]` (500 sh uncapped) |
| **3\. Moderate-Gap Growth (Wheel)** (*ANET, AVGO high-basis*) | `11% ≤ J_99,5d < 18%`, `wheel_ok = 1` | **42 DTE** | **80%** (*20% uncapped*) | **2 Tiers:** Tier A \= `ceil(M/2)`, Tier B \= `floor(M/2)`, Tier C \= `0` (*`M = floor(0.80 × N)`*) | 1,000 sh → `[4, 4, 0]` (200 sh uncapped) |
| **4\. Fat-Tail Jump / Squeeze** (*TSLA, ARM, NVDA*) | `J_99,5d ≥ 18%` (*60% cap if `≥ 25%`*) | **49 DTE** | **67% / 60%** | **2 Tiers:** Tier A \= `ceil(M/2)`, Tier B \= `floor(M/2)`, Tier C \= `0` | 1,500 TSLA → `[5, 5, 0]`; 1,000 ARM → `[3, 3, 0]` |

* **Small-Lot Edge Rules (`N ≤ 3`):** **100** sh (`N=1`) → `[1]`; **200** sh (`N=2`) → `[1, 1]` (`[1]` if extreme low-basis jump); **300** sh (`N=3`) → `[1, 1]` on Low-Basis Core or `[2, 1]` on High-Basis Wheel.  
* **Dynamic Buyback Escrow Watermark Scaling & Safety Invariants:** Buyback Escrow Target Watermark automatically scales to **3.0% of active Low-Basis Core notional** (rounded to nearest \$1,000, \$10,000 minimum floor; High-Basis Wheel sleeves add \$0 Escrow requirement). Adding shares recalculates **weighted-average cost basis**; removing shares enforces a **Naked Call Safety Guard** that blocks any share reduction below **`100 × Open Short CALL Contracts`**.

## **2.3 Risk Gates, Defensive Ladder & Basis-Floor Invariants**

* **4-Zone Variance Risk Premium (VRP \= Target-DTE ATM IV − 30d Yang-Zhang RV) Gate:**  
  1. *Hard Stand-Down (`VRP < Min VRP − 2.5 pts`):* Write 0 new contracts.  
  2. *Thin VRP (`Min VRP − 2.5 ≤ VRP < Min VRP`):* Deploy Tranche A only, tightening entry Delta by **−0.04 Δ** (floor 0.08 Δ); keep Tranches B and C dry.  
  3. *Green VRP (`Min VRP ≤ VRP < Min VRP + 1.5 pts`):* Deploy staggered Tranches A and B (preferring ≥ \+0.45% green intraday pushes).  
  4. *Rich VRP (`VRP ≥ Min VRP + 1.5 pts`):* Deploy Tranches A and B, plus tactical `+2c` Tranche C on MSFT/AMZN on strong green days (≥ \+0.75% spot change).  
* **3-Tier Low-Basis Defensive Ladder (`high_basis_wheel_ok = 0`):**  
  * *Tier 1 (`0.32 ≤ Δ < 0.42`):* Up-and-out QCC roll (+28 to \+35 days, `≥ 35 DTE`, `Strike ≥ Spot`, `New Δ ≤ 0.22`) for a **net credit or \$0.00 even** after \$11.40/c friction. Brier scored `y = 0`.  
  * *Tier 2 (`0.42 ≤ Δ < 0.65`, no net-credit roll):* Tap Buyback Escrow for a net debit **capped at 1.5× original root credit**, rolling \+35 to \+45 days to an OTM (`≤ 0.24 Δ`) QCC strike. Brier scored `y = 1`.  
  * *Tier 3 (`Δ ≥ 0.65`, expiration ITM, or all QCC rolls exceed 1.5× cap):* Refuse 6–9 month zombie calls. **Buy-to-Close outright** from Buyback Escrow to harvest the 37% short-term tax loss shield, and lock the slot until **14-day Wilder RSI drops below 65**. Brier scored `y = 1`.  
* **High-Basis Wheel Fork & 3-Zone Underwater Cost-Basis Floor (`high_basis_wheel_ok = 1`):**  
  * Accepts free Tier-1 net-credit QCC rolls (`net_roll_cash ≥ $0` with `new_strike > cur_strike`), but sets **`tier2_max_debit_cap = $0.00`**. When net-credit rolls run out, allows profitable assignment (`LET_ASSIGNED_WHEEL`, Brier `y = 0`) and immediately pitches a **35–42 DTE `0.25 Δ` Cash-Secured Put**.  
  * **Hard Basis Floor on Covered Calls:** Enforces `Strike ≥ max(Spot × 1.005, Effective Cost Basis)`. During mild drawdowns, clamps strike upward to basis only if `Δ ≥ 0.08`, `STO Mid ≥ $0.25/sh`, and `Annualized Net Yield ≥ 3.5%`; during deep drawdowns, triggers `UNDERWATER BASIS GUARD` and holds shares uncapped for recovery.  
* **Rolling 20-Trade Brier Score Auto-Calibration:**  
  * On every 20-trade rolling window per ticker, if `Empirical Breach Rate (ȳ) > 1.5 × Mean Entry Delta (p̄)`, automatically decrement `max_entry_delta` by **−0.02** (floor `0.08`) and raise `min_vrp_pts` by **\+1.5 pts** (ceiling `8.0`).

# **3\. System, Data & Deployment Architecture**

## **3.1 Software Module Architecture**

The Python suite is organized into modular, single-responsibility scripts managed with `uv`:

1. **`portfolio_manager.py` (Dynamic Portfolio Holdings CRUD & Backtest-Driven Tier Allocator):**  
   * Owns `ensure_portfolio_manager_schema()`, `initialize_portfolio()`, `manage_portfolio_holding()` (`set`, `add`, `remove`, `delete` with weighted-average cost basis updates, the Naked Call Safety Guard against open short CALL contracts, and 3.0% Low-Basis Core Escrow watermark scaling via `_recompute_escrow_watermark()`), `allocate_contracts_to_tiers()`, `list_portfolio_holdings()`, and `calibrate_initial_portfolio_tiers()` (5-year OHLC \+ `^VIX` empirical jump/rescue-drag sweep outputting `[Tier A, Tier B, Tier C]` JSON arrays to SQLite and a 3-Wave Day-1 Staggered Rollout Plan).  
2. **`portfolio_regime_monitor.py` (Core Ledger & Analytics Engine):**  
   * Owns the SQLite connection, dividend-adjusted Black-Scholes call pricer, 30-day Yang-Zhang realized volatility estimator, position open/close accounting, 25% Buyback Escrow withholding (capped at \$50,000), rolling 20-trade Brier auto-calibration, EOD exception scanner, and Saturday `weekend-report`.  
3. **`daily_intraday_advisor.py` (Twice-Daily Intraday Scheduler & Entry Recommender):**  
   * Runs at **10:30 AM ET (Open \+ 1h)** and **3:00 PM ET (Close − 1h)** with NYSE holiday and 1:00 PM ET early-close awareness. Audits active `CALL` and `PUT` positions, attaches \#1 QCC rolls or `0.25 Δ` Wheel CSP flip tickets, evaluates idle slots (with `load_dynamic_tranche_slots()` reading live `[Tier A, Tier B, Tier C]` JSON arrays from SQLite instead of static Python dictionaries) against stagger/VRP/RSI/earnings/basis-floor gates, deduplicates intraday alerts, and dispatches color-coded Discord webhook embeds.  
4. **`roll_evaluator_tab.py` (Tax-Equivalence Roll & Wheel Scoring Engine \+ Streamlit UI):**  
   * Houses the progressive 2026 Fed \+ WA LTCG calculator, IRS § 1092 QCC validator, `score_roll_candidates()` bifurcated Low-Basis/Wheel ranker, `solve_wheel_csp_reentry()` 0.25 Δ put pricer, `ensure_wheel_schema()` SQLite migrator, and the Streamlit interactive Hollow/Filled Diamond roll surface tab.  
5. **`brier_dashboard_tab.py` (Live VRP Desk Gauges & Historical Brier Telemetry UI):**  
   * Renders top-of-page radial Plotly VRP gauges (`go.Indicator`), the 10d/30d Yang-Zhang RV vs. 35d/49d ATM IV term-structure chart (with Post-Earnings Ghost-RV detection), Murphy (1973) Brier reliability/resolution decomposition with 95% Wilson confidence intervals, VRP vs. 50-DMA cohort scatter, and Buyback Escrow underwater drawdown curves.  
6. **`options_agent_bot.py` (Discord Slash-Command Daemon & Gemini Function-Calling Agent):**  
   * Runs a persistent `discord.py` 2.x bot exposing `/options` slash commands (with live SQLite position autocomplete) and wraps ledger/chain solvers as strongly typed Python tools for `google-genai` automatic multi-step tool calling.  
7. **`backtest_vbt_covered_calls.py`, `backtest_intraday_dte_tradeoff.py`, & `optimize_vrp_delta_surface.py` (VectorBT Research & Surface Suite):**  
   * Reconstructs 5-year split-adjusted OHLC \+ VIX \+ dividend/earnings volatility surfaces (handling AMZN 20:1, TSLA 3:1, and NFLX Nov 2025 10:1 splits), simulates weekly vs. 2x-daily intraday checkpoints inside `vectorbt`, sweeps 540 `(Entry Delta × Min VRP)` parameter cells with 3×3 neighborhood plateau smoothing and Deflated Sharpe Ratios, and syncs optimal rules back to SQLite.  
8. **`test_strategy_invariants.py` (Offline Deterministic Verification Suite):**  
   * 18-case `pytest` suite mocking `yfinance` chains and isolated `tmp_path` SQLite databases to verify § 1092 boundaries, progressive WA \$290k tax straddles, Wheel \$0-Escrow forks, 3-zone underwater basis clamping, Form 8949 put basis persistence, and 20-trade Brier auto-tightening.

## **3.2 SQLite Database Schema (`options_brier_ledger.db`)**

Configured with `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=5000;` so Cron jobs, the 24/7 Discord bot, and Streamlit read/write concurrently without lock contention:

* **`ticker_rules`:**`ticker (PK)`, `shares_owned`, `max_active_contracts`, `target_dte`, `max_entry_delta`, `min_vrp_pts`, `zero_hold_earnings`, `updated_at`, `high_basis_wheel_ok`, `effective_cost_basis`, `tranche_slots_json`, `is_active`, `jump_99_5d_pct`, `rescue_drag_ratio`.  
* **`positions`:** `id (PK)`, `ticker`, `strike`, `expiration`, `contracts`, `entry_date`, `entry_spot`, `entry_credit_per_share`, `entry_delta`, `entry_iv`, `entry_rv`, `entry_vrp_pts`, `dist_50dma_pct`, `share_cost_basis`, `status ('OPEN'|'CLOSED')`, `option_type ('CALL'|'PUT')`.  
* **`brier_ledger`:** `id (PK)`, `position_id (FK)`, `ticker`, `closed_date`, `p_forecast`, `y_outcome`, `brier_component`, `net_pnl_after_friction`, `exit_reason`, `entry_vrp_pts`, `dist_50dma_pct`.  
* **`escrow_ledger`:** `id (PK)`, `ts`, `position_id`, `delta_cash` (+25% withhold inflows up to \$50k cap; negative outflows on Tier-2/3 net losses), `note`.  
* **`alert_dispatch_log`:** `(trade_date, alert_key) (PK)`, `session`, `dispatched_at` (prevents duplicate afternoon pings on non-urgent morning alerts while always re-alerting unresolved `URGENT` or `WHEEL` actions).  
* **`portfolio_meta`:**`key (PK)`, `value_num`, `value_text`, `updated_at` (stores portfolio-wide dynamic parameters including `escrow_target_cap`).

## **3.3 Recommended Hardware & Network Deployment**

* **Host Appliance:** **Apple Mac mini M4** (10-core CPU, 16GB or 24GB unified RAM, 512GB SSD, Gigabit Ethernet, \~4W idle power draw) running on your **home residential ISP IP** (eliminating AWS/GCP datacenter IP blocks from Yahoo Finance) backed by a **600VA UPS battery** (\~3–4 hours runtime for Mac mini \+ router).  
* **Process Isolation & Remote Access:** Run services via `crontab` / OrbStack Docker Compose anchored to `CRON_TZ=America/New_York`. Bind Streamlit strictly to **Tailscale Mesh VPN** (`100.x.y.z:8501`) for zero-port-forwarding access from iPad, laptop, or phone worldwide, paired with nightly offsite SQLite `.backup` replication.

# **4\. Enabled User Journeys**

## **Journey 0: Initial Portfolio Onboarding, Dynamic Holdings CRUD & Backtest Tier Setup**

1. User initializes the book via `portfolio_manager.py init-book` or adds/resizes individual positions via `add`, `remove`, `set`, or `delete`. Adding shares automatically updates weighted-average cost basis and auto-infers `high_basis_wheel_ok` (\<25% embedded gain → Wheel; ≥25% → Core Protected), while `remove` blocks any trim that would leave open short calls uncovered.  
2. User runs `portfolio_manager.py calibrate-tiers --years 5`. The engine pulls 5 years of split-adjusted OHLC \+ `^VIX` data per active stock, computes 99th-percentile 5-day jump tails and 3×3 plateau-smoothed rescue drag, sizes `[Tier A, Tier B, Tier C]` and uncapped shares, updates `ticker_rules` and `portfolio_meta.escrow_target_cap` in SQLite, and prints a **3-Wave Day-1 Staggered Rollout Schedule** (Wave 1 Tier A today if VRP clears floor; Wave 2 Tier B \+10/+14 days later; Wave 3 Tier C \+20/+28 days on ≥+0.75% green Rich-VRP days) to prevent Day-1 expiration clustering.  
3. Subsequent 10:30 AM ET and 3:00 PM ET runs of `daily_intraday_advisor.py` automatically pick up the newly added or resized tickers via `load_dynamic_tranche_slots()`.

## **Journey 1: Twice-Daily Intraday Desk Scan & Idle Tranche Entry**

4. At **10:30 AM ET** (Open \+ 1h) and **3:00 PM ET** (Close − 1h), `daily_intraday_advisor.py` runs automatically.  
5. If all open tranches sit below `0.32 Δ`, below `55%` profit, clear of ex-dividend/earnings gates, and idle slots are gated by stagger or thin VRP, the bot **stays completely silent** (zero notification fatigue).  
6. When an idle slot clears its 10/14-day stagger and VRP enters the Green/Rich arc, Discord receives a green **`[NEW CALL ENTRY]`** embed showing live spot, intraday % change, 14d RSI, exact expiration/strike, mid-price STO limit, 45% GTC BTC price, annualized yield, and the copy-paste `open` CLI command.  
7. User places the STO \+ resting 45% GTC BTC order in their brokerage and logs the fill to SQLite.

## **Journey 2: Threatened Low-Basis Core Position Defense**

1. A multi-day rally pushes a low-basis `TSLA` or `MSFT` short call to `0.34 Δ` (early watch) or `≥ 0.38 Δ` (urgent breach), or `MSFT` enters a 4-trading-day ex-dividend pin (`ITM` with `Extrinsic < 1.25 × Div`).  
2. The Discord alert arrives pre-populated with the **\#1 IRS § 1092 QCC Roll** (`new_exp`, `new_strike ≥ spot`, `new_dte > 30`, net 2-leg credit/debit after \$11.40/c friction, and exact dollars of 30.8% Fed \+ WA LTCG tax saved).  
3. Optionally, the user opens `roll_evaluator_tab.py` over Tailscale to visually inspect the Hollow-to-Filled Diamond roll trajectory or stress-test an additional \+10% spot gap before executing the 2-leg spread order (or Tier-3 Outright BTC if all QCC rolls exceed the 1.5× debit cap).

## **Journey 3: High-Basis Expansion Wheel Revolution (`ANET` / `ARM`)**

1. An `ANET` or `ARM` short call (`high_basis_wheel_ok = 1`) rallies past `0.38 Δ`.  
2. If a free Tier-1 net-credit QCC roll exists, the advisor pitches the free strike lift. Once every OTM roll requires a cash debit, the advisor **blocks Buyback Escrow usage**, emits a purple **`[WHEEL]`** card instructing the user to allow profitable assignment, and displays the pre-priced **`0.25 Δ` Cash-Secured Put** re-entry ticket.  
3. After Friday assignment, the user logs `close --debit 0.00 --breached 0 --reason LET_ASSIGNED_WHEEL`. On Monday at 10:30 AM ET, the advisor bypasses the 14-day stagger and pitches the `0.25 Δ` CSP.  
4. If the CSP later assigns shares during a sector pullback, `resolve_ticker_cost_bases()` records `Put Strike − Put Credit` as the new Form 8949 floor and clamps future Covered Calls at or above that basis (or stands down during deep washouts).

## **Journey 4: Conversational Portfolio Q\&A From Phone via Discord \+ Gemini**

1. Away from a desk, the user runs `/options eod-scan`, `/options roll-eval` (using live SQLite position autocomplete), or `/options ask prompt:"What happens to my Escrow reserve if TSLA gaps to $415 tomorrow?"` in Discord.  
2. `options_agent_bot.py` invokes Gemini (`google-genai` SDK) with automatic Python tool calling across live `yfinance` option chains and `options_brier_ledger.db`, returning exact strike, friction, tax-shield, and Escrow numbers in seconds.

## **Journey 5: Saturday Calibration Audit & Semi-Annual Surface Optimization**

1. Saturday morning (`11:30 AM ET`), `weekend-report` summarizes VRP gates, Escrow progress toward \$50,000, and per-ticker Brier calibration scores.  
2. User opens `brier_dashboard_tab.py` to inspect the 4 radial VRP gauges, the 10d/30d RV vs. 35d/49d IV term structure (spotting Post-Earnings Ghost RV), and the Reliability Curve's 1.5× Auto-Tighten Zone.  
3. Every 6 months (or when adding new tickers), user runs `optimize_vrp_delta_surface.py --years 5 --plot --apply-db` to sweep 540 path-dependent VectorBT simulations and commit plateau-stabilized `(max_entry_delta, min_vrp_pts)` rules to SQLite, followed by `pytest` invariant verification.

# **5\. Complete List of Commands Available to Final Users**

## **5.1 Portfolio Initialization, Holdings CRUD & Tier Calibration CLI (portfolio\_manager.py)**

* `uv run portfolio_manager.py [--db PATH] init-book` — Bulk-seeds the baseline 6,000-share Low-Basis Core (`MSFT`, `TSLA`, `AMZN`, `NFLX`) \+ High-Basis Wheel (`ANET`, `ARM`) holdings and computes the initial Escrow target watermark.  
* `uv run portfolio_manager.py [--db PATH] list` — Prints a formatted table of all active holdings, policy (`CORE` vs. `WHEEL`), shares owned, effective cost basis, `[Tier A, B, C]` contract slots, uncapped shares, DTE, max Delta, and min VRP.  
* `uv run portfolio_manager.py [--db PATH] set --ticker STR --shares INT [--basis FLOAT] [--wheel {0,1}]` — Sets exact share count and cost basis for a new or existing ticker.  
* `uv run portfolio_manager.py [--db PATH] add --ticker STR --shares INT [--basis FLOAT] [--wheel {0,1}]` — Increments share count on a holding, automatically computing weighted-average cost basis and resizing coverable tier slots.  
* `uv run portfolio_manager.py [--db PATH] remove --ticker STR --shares INT [--basis FLOAT]` — Trims share count while enforcing the Naked Call Safety Guard against open short `CALL` contracts.  
* `uv run portfolio_manager.py [--db PATH] delete --ticker STR` — Deactivates a ticker from active scans once all open `CALL` and `PUT` positions are closed, and rescales the Core Escrow target watermark.  
* `uv run portfolio_manager.py [--db PATH] calibrate-tiers [--years 5]` — Runs 5-year empirical backtest calibration across all active holdings to optimize `[Tier A, Tier B, Tier C]` contract splits, DTE, max Delta, and min VRP in SQLite, and outputs the 3-Wave Day-1 Staggered Rollout Plan.

## **5.2 Portfolio Ledger & Lifecycle CLI (`portfolio_regime_monitor.py`)**

* `uv run portfolio_regime_monitor.py [--db PATH] init`  
  Initializes `options_brier_ledger.db` tables (`ticker_rules`, `positions`, `brier_ledger`, `escrow_ledger`) and seeds baseline ticker rules.  
* `uv run portfolio_regime_monitor.py [--db PATH] open --ticker {MSFT,TSLA,AMZN,NFLX} --strike FLOAT --exp YYYY-MM-DD --contracts INT --credit FLOAT --basis FLOAT`  
  Logs a newly opened short tranche, computes entry Greeks/VRP/50-DMA distance, routes 25% of net credit into Buyback Escrow (up to \$50,000), and prints the 45% resting GTC BTC price.  
* `uv run portfolio_regime_monitor.py [--db PATH] close --id INT --debit FLOAT --breached {0,1} --reason STRING`  
  Closes an open tranche, deducts round-trip leg friction (\$0 exit friction if `--debit 0.00`), debits Buyback Escrow on net cash losses, logs `(p_forecast - y_outcome)^2` to `brier_ledger` (use `--reason LET_ASSIGNED_WHEEL` or `PUT_ASSIGNED_WHEEL` for Wheel transitions), and runs the 20-trade Brier auto-calibration check.  
* `uv run portfolio_regime_monitor.py [--db PATH] eod-check`  
  Runs the lightweight silent-unless-breached EOD scan for `Δ ≥ 0.38`, MSFT ex-dividend pins, and ≤8-day earnings blackouts.  
* `uv run portfolio_regime_monitor.py [--db PATH] weekend-report`  
  Prints the formatted Saturday console table of live spot, 45d IV, 30d Yang-Zhang RV, VRP regime gates, Escrow watermark balance, and cumulative Brier Score / Net P\&L per ticker.

## **5.3 Twice-Daily Intraday Advisor CLI (`daily_intraday_advisor.py`)**

* `uv run daily_intraday_advisor.py --session morning`  
  10:30 AM ET (Open \+ 1h) scheduled scan: audits active `CALL`/`PUT` lots, attaches \#1 QCC rolls or Wheel 0.25 Δ CSP tickets, pitches green-window idle-lot STO tickets, and deduplicates alerts.  
* `uv run daily_intraday_advisor.py --session afternoon`  
  3:00 PM ET (Close − 1h) scheduled scan (or 12:00 PM ET on early-close holidays): re-alerts unresolved `URGENT` and `WHEEL` actions and pitches afternoon entries before the 4:00 PM ET close.  
* `uv run daily_intraday_advisor.py --session manual --force --always-notify`  
  Bypasses weekend/holiday guards and daily deduplication to force a full console \+ Discord diagnostic brief on demand.

## **5.4 Interactive Streamlit Dashboards**

* `uv run streamlit run brier_dashboard_tab.py`  
  Launches the Live VRP Radial Gauges, 10d/30d RV vs. 35d/49d IV Term-Structure panel, Murphy Brier Reliability Curve, VRP Regime Scatter, and Buyback Escrow Drawdown dashboard (includes a 1-click 72-trade synthetic demo seeder).  
* `uv run streamlit run roll_evaluator_tab.py`  
  Launches the interactive Tax-Equivalence Up-and-Out Roll & High-Basis Wheel Evaluator (supports loading live `OPEN` SQLite positions or manual stress-test overrides).

## **5.5 Discord Slash Commands & Bot Daemon (`options_agent_bot.py`)**

* `uv run options_agent_bot.py`  
  Starts the 24/7 Discord slash-command bot, scheduled alert loop, and Gemini tool-calling agent.  
* `/options eod-scan [force_all: True|False]`  
  Audits open SQLite positions in Discord and renders rich embeds with \#1 § 1092 QCC roll strikes (set `force_all: True` to score healthy `< 0.38 Δ` tranches too).  
* `/options roll-eval position_id:<Autocomplete> [spot_override: FLOAT] [ytd_ltcg_used: FLOAT]`  
  Autocompletes from active SQLite `OPEN` tranches and computes the ranked § 1092 roll matrix and avoided Fed \+ WA LTCG tax at live or stress-tested spot prices.  
* `/options whatif-roll ticker:{TSLA,MSFT,AMZN,NFLX} strike:FLOAT expiration:YYYY-MM-DD contracts:INT orig_credit:FLOAT cost_basis:FLOAT [spot_override:FLOAT]`  
  Evaluates rolls for any hypothetical or unlogged option position directly inside Discord.  
* `/options ask prompt:"<Natural Language Question>"`  
  Queries the Gemini 2.5 Pro Options Risk Agent with automatic tool execution over live `yfinance` chains and `options_brier_ledger.db`.

## **5.6 VectorBT Backtesters, 2D Surface Optimizer & Pytest Verification**

* `uv run backtest_vbt_covered_calls.py [--years 5] [--csv FILE] [--plot]`  
  Benchmarks `0.12 Δ` vs. `0.18 Δ` across `45 DTE` and `56 DTE` over 5 years in `vectorbt` against 6,000-share Buy & Hold.  
* `uv run backtest_intraday_dte_tradeoff.py [--years 5] [--plot] [--apply-winner] [--db PATH]`  
  Compares 1x/week review vs. 2x-daily intraday monitoring across `45/56`, `35/45`, and the winning `35/35/42/49` Hybrid DTE split; `--apply-winner` writes the Hybrid DTEs into SQLite `ticker_rules`.  
* `uv run optimize_vrp_delta_surface.py [--years 5] [--csv FILE] [--plot] [--apply-db] [--db PATH]`  
  Runs 540 5-year VectorBT simulations sweeping `Entry Delta (0.08..0.24)` × `Min VRP (-2.0..+5.0)`, exports 2D heatmaps and 3D surfaces, and (`--apply-db`) commits 3×3 plateau-optimal rules to SQLite.  
* `uv run pytest -v test_strategy_invariants.py`  
  Executes all 18 deterministic offline unit and tax/QCC/Wheel/basis-floor invariant tests.

# **6\. Command-to-Python Function Call Mapping**

| User Command / Entrypoint | Module | Primary Entry Function | Downstream Python Functions & Methods Invoked |
| :---- | :---- | :---- | :---- |
| `portfolio_manager.py init-book` | `portfolio_manager.py` | `initialize_portfolio()` | `ensure_portfolio_manager_schema()`; `manage_portfolio_holding()` → `MarketAnalytics.fetch_ticker_snapshot()`, `allocate_contracts_to_tiers()`, `_recompute_escrow_watermark()`; `list_portfolio_holdings()` |
| `portfolio_manager.py set / add / remove` | `portfolio_manager.py` | `manage_portfolio_holding()` | `ensure_portfolio_manager_schema()` → `CalibrationLedger.__init__()`, `ensure_wheel_schema()`; `MarketAnalytics.fetch_ticker_snapshot()`; `allocate_contracts_to_tiers()`; `_recompute_escrow_watermark()`; `list_portfolio_holdings()` |
| `portfolio_manager.py delete` | `portfolio_manager.py` | `manage_portfolio_holding(action="delete")` | `ensure_portfolio_manager_schema()`; `_recompute_escrow_watermark()`; `list_portfolio_holdings()` |
| `portfolio_manager.py list` | `portfolio_manager.py` | `list_portfolio_holdings()` | `ensure_portfolio_manager_schema()` |
| `portfolio_manager.py calibrate-tiers` | `portfolio_manager.py` | `calibrate_initial_portfolio_tiers()` | `ensure_portfolio_manager_schema()`; `_fetch_single_ticker_5yr_panel()` → `compute_yang_zhang_rv_series()`, `compute_rsi_series()`; `allocate_contracts_to_tiers()`; `solve_otm_strike_for_delta()`; `scipy.ndimage.uniform_filter()`; `_recompute_escrow_watermark()`; `_print_setup_blueprint()` |
| `portfolio_regime_monitor.py init` | `portfolio_regime_monitor.py` | `build_cli() → CalibrationLedger.__init__()` | `CalibrationLedger._init_schema()`, `CalibrationLedger._connect()` |
| `portfolio_regime_monitor.py open ...` | `portfolio_regime_monitor.py` | `CalibrationLedger.open_tranche()` | `MarketAnalytics.fetch_ticker_snapshot()` → `MarketAnalytics.yang_zhang_rv()`, `MarketAnalytics._fetch_atm_iv()`; `MarketAnalytics.evaluate_short_call()` → `MarketAnalytics.bs_call_delta_and_price()`; `FrictionConfig.leg_cost()`; `CalibrationLedger.get_escrow_balance()` |
| `portfolio_regime_monitor.py close ...` | `portfolio_regime_monitor.py` | `CalibrationLedger.close_tranche()` | `FrictionConfig.leg_cost()`; `CalibrationLedger._run_auto_calibration()`; `CalibrationLedger.get_escrow_balance()` |
| `portfolio_regime_monitor.py eod-check` | `portfolio_regime_monitor.py` | `EODAlertEngine.run_eod_scan()` | `CalibrationLedger.get_ticker_rules()`; `MarketAnalytics.fetch_ticker_snapshot()`; `MarketAnalytics.evaluate_short_call()`; `FrictionConfig.leg_cost()`; `EODAlertEngine._dispatch_webhook()` |
| `portfolio_regime_monitor.py weekend-report` | `portfolio_regime_monitor.py` | `generate_weekend_report()` | `CalibrationLedger.get_ticker_rules()`; `CalibrationLedger.get_escrow_balance()`; `MarketAnalytics.fetch_ticker_snapshot()` |
| `daily_intraday_advisor.py --session ...` | `daily_intraday_advisor.py` | `main()` | `is_us_market_session_valid()`; `ensure_wheel_schema()`; `ensure_dedup_table()`; `load_wheel_flags()`; `load_dynamic_tranche_slots()`; `fetch_intraday_context()` → `MarketAnalytics.fetch_ticker_snapshot()`; `audit_active_positions()` → `MarketAnalytics.evaluate_short_call()`, `solve_top_roll_for_tranche()`, `solve_wheel_csp_reentry()`, `bs_put_price_and_abs_delta()`; `recommend_idle_tranche_entries()` → `resolve_ticker_cost_bases()`, `pick_live_entry_call()`, `solve_wheel_csp_reentry()`; `was_already_alerted_today()`; `post_discord_intraday_brief()`; `record_alert_dispatched()` |
| `streamlit run brier_dashboard_tab.py` | `brier_dashboard_tab.py` | `render_brier_calibration_tab()` | `load_ledger_tables()`; `render_live_vrp_banner()` → `fetch_live_vrp_term_structure()` (`_yang_zhang_rv()`, `_extract_clean_atm_iv()`, `_invert_bs_atm_iv()`, `classify_vrp_gate()`), `build_single_vrp_gauge()`, `build_iv_rv_term_structure_figure()`; `seed_demo_data()` (on button click); `compute_brier_decomposition()`; `build_calibration_figure()`; `build_rolling_brier_figure()`; `build_vrp_regime_figure()`; `build_escrow_drawdown_figure()` |
| `streamlit run roll_evaluator_tab.py` | `roll_evaluator_tab.py` | `render_tax_roll_evaluator_tab()` | `load_open_positions_rules_and_escrow()` → `ensure_wheel_schema()`; `fetch_live_or_synthetic_roll_surface()` → `bs_call_price_and_delta()`; `score_roll_candidates()` → `compute_assignment_tax()`, `is_qualified_covered_call()`; `solve_wheel_csp_reentry()` → `bs_put_price_and_abs_delta()`; `build_roll_trajectory_figure()`; `build_tax_equivalence_bar_figure()` |
| `/options eod-scan` *(Discord Slash)* | `options_agent_bot.py` | `OptionsSlashGroup.eod_scan()` | `scan_all_open_breaches_with_optimal_rolls()` → `CalibrationLedger.get_escrow_balance()`, `CalibrationLedger.get_ticker_rules()`, `MarketAnalytics.fetch_ticker_snapshot()`, `MarketAnalytics.evaluate_short_call()`, `solve_top_roll_for_tranche()` (`fetch_roll_surface_headless()`, `score_roll_candidates()`); `build_roll_plan_embed()` |
| `/options roll-eval` *(Discord Slash)* | `options_agent_bot.py` | `OptionsSlashGroup.roll_eval()` | `open_position_autocomplete()`; `solve_top_roll_for_tranche()` → `fetch_roll_surface_headless()`, `bs_call_price_and_delta()`, `score_roll_candidates()`; `CalibrationLedger.get_escrow_balance()`; `build_roll_plan_embed()` |
| `/options whatif-roll` *(Discord Slash)* | `options_agent_bot.py` | `OptionsSlashGroup.whatif_roll()` | `solve_top_roll_for_tranche()` → `fetch_roll_surface_headless()`, `score_roll_candidates()`; `build_roll_plan_embed()` |
| `/options ask` *(Discord Gemini Agent)* | `options_agent_bot.py` | `OptionsSlashGroup.ask_agent() → run_gemini_options_agent_sync()` | `genai.Client().models.generate_content()` auto-dispatching to `tool_get_open_positions_and_escrow()`, `tool_evaluate_optimal_roll_by_position_id()`, `tool_evaluate_hypothetical_roll()`, and `tool_run_eod_breach_and_roll_scan()` |
| `backtest_vbt_covered_calls.py` | `backtest_vbt_covered_calls.py` | `main()` | `fetch_5yr_backtest_dataset()` → `compute_yang_zhang_rv_series()`, `compute_rsi_series()`; `simulate_variant()` → `bs_call_price_delta()` (`skewed_call_iv()`), `solve_otm_strike_for_delta()`; `build_vectorbt_portfolios()` → `vbt.Portfolio.from_orders()`, `vbt.returns()` |
| `backtest_intraday_dte_tradeoff.py` | `backtest_intraday_dte_tradeoff.py` | `main()` | `fetch_5yr_intraday_proxy_dataset()`; `run_cadence_simulation()` → `bs_call_price_delta()`, `solve_otm_strike_for_delta()`; `evaluate_in_vectorbt()` → `vbt.Portfolio.from_orders()`; `apply_hybrid_dte_to_sqlite()` |
| `optimize_vrp_delta_surface.py` | `optimize_vrp_delta_surface.py` | `main() / render_parameter_surface_tab()` | `fetch_5yr_backtest_dataset()`; `run_2d_surface_sweep_for_ticker()` → `precompute_entry_lookup()`, `simulate_single_ticker_cell()`, `vbt.returns().deflated_sharpe_ratio()`, `scipy.ndimage.uniform_filter()`; `build_4ticker_heatmap_grid()`; `build_ticker_3d_surface()`; `apply_optima_to_sqlite()` |
| `pytest -v test_strategy_invariants.py` | `test_strategy_invariants.py` | `pytest runner` | `TestSection1092QCCGuard`, `TestProgressiveFedAndWATaxMath`, `TestHighBasisWheelZeroEscrowFork`, `TestUnderwaterCostBasisFloorGuard`, `TestBrierAutoCalibrationTrigger` |

# **7\. AQL Repository Integration & Phased Implementation Plan**

This section defines the modular integration blueprint and step-by-step rollout plan for embedding the 6,000-Share Covered Option & Wheel Engine into the **Alb Quant Lab (`aql`)** infrastructure without coupling irrevocable tax-lot/Escrow state to high-churn market-data caches. *(Note: Exact directory paths in `albeme0/aql` will be bound once the repository tree and `pyproject.toml` are inspected directly).*

## **7.1 Infrastructure & Database Integration Verdict: Modular Package \+ Dual-SQLite Isolation**

8. **Single Monorepo (`aql`), Unified `uv` Environment:**  
   * Host the options engine inside `aql` as a dedicated strategy sub-package (e.g., `src/aql/options_wheel/` or `strategies/options_wheel/`) rather than maintaining a second standalone repository.  
   * Share a single `pyproject.toml` and `uv.lock` (`yfinance`, `numpy`, `pandas`, `scipy`, `vectorbt`, `plotly`, `streamlit`, `discord.py`, `google-genai`, `pytest`) and reuse centralized `.env` credentials (`OPTIONS_WEBHOOK_URL`, `DISCORD_BOT_TOKEN`, `DISCORD_ALERT_CHANNEL`, `GEMINI_API_KEY`).  
9. **Dual-SQLite WAL Separation (`ATTACH DATABASE` Pattern):**  
   * **Keep `options_brier_ledger.db` Isolated from Raw Market-Data Caches:** Transactional tables (`ticker_rules`, `positions`, `brier_ledger`, `escrow_ledger`, `portfolio_meta`, `alert_dispatch_log`) remain in their own dedicated SQLite `WAL` file (`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;`).  
   * **Why Separate `.db` Files:** Historical OHLCV/chain caches experience heavy bulk writes and can always be re-downloaded, whereas `options_brier_ledger.db` (\< 5 MB) holds irreplaceable IRS Form 8949 cost-basis floors, \$50,000 Buyback Escrow accounting, and 20-trade Brier history requiring atomic post-trade `.backup` snapshots. Cross-database analytics use SQLite `ATTACH DATABASE` read-only joins when needed.  
10. **Shared Adapter Layer Between AQL Core & Options Engine:**  
    * **Market Data & Indicators Adapter:** Route `MarketAnalytics.fetch_ticker_snapshot()`, 30-day/10-day Yang-Zhang RV, 50-DMA, and 14-day Wilder RSI through AQL's shared market-data fetcher/cache layer (keeping direct `yfinance` option-chain pulls in a clean provider interface so Tradier/Schwab/Polygon feeds can swap in later without touching strategy rules).  
    * **Notifications & Agent Tooling:** Consolidate Discord webhook dispatchers and register the 4 typed Gemini tool functions (`tool_get_open_positions_and_escrow`, `tool_evaluate_optimal_roll_by_position_id`, `tool_evaluate_hypothetical_roll`, `tool_run_eod_breach_and_roll_scan`) alongside AQL's existing agent/MCP tool registry.

## **7.2 Target Package Layout Inside `aql`**

* `aql/options_wheel/`  
  * `__init__.py` — Package exports and version metadata.  
  * `ledger.py` *(from `portfolio_regime_monitor.py`)* — `FrictionConfig`, `TaxAndEscrowConfig`, `TickerRule`, `CalibrationLedger`, `EODAlertEngine`, and Saturday `generate_weekend_report()`.  
  * `portfolio_manager.py` — `ensure_portfolio_manager_schema()`, `initialize_portfolio()`, `manage_portfolio_holding()`, `allocate_contracts_to_tiers()`, and `calibrate_initial_portfolio_tiers()`.  
  * `analytics.py` *(from `MarketAnalytics` \+ `roll_evaluator_tab.py`)* — Dividend-adjusted Black-Scholes call/put pricers, Yang-Zhang RV, `compute_assignment_tax()`, `is_qualified_covered_call()`, `score_roll_candidates()`, and `solve_wheel_csp_reentry()`.  
  * `intraday_advisor.py` *(from `daily_intraday_advisor.py`)* — NYSE session/early-close calendar, `audit_active_positions()`, `resolve_ticker_cost_bases()`, `pick_live_entry_call()`, `recommend_idle_tranche_entries()`, alert deduplication, and Discord embed dispatcher.  
  * `discord_bot.py` *(from `options_agent_bot.py`)* — `OptionsAgentBot`, `/options` slash commands (`eod-scan`, `roll-eval`, `whatif-roll`, `ask`), and `google-genai` tool wrappers.  
  * `ui/` — Unified Streamlit app mounting `brier_dashboard_tab.py` (Live VRP Radial Gauges \+ Brier/Escrow Telemetry), `roll_evaluator_tab.py` (Tax-Equivalence & Wheel Evaluator), and `optimize_vrp_delta_surface.py` (2D Delta × VRP Surface Optimizer).  
  * `research/` — `backtest_vbt_covered_calls.py`, `backtest_intraday_dte_tradeoff.py`, and `optimize_vrp_delta_surface.py`.  
* `tests/options_wheel/test_strategy_invariants.py` — Offline 18-check `pytest` invariant suite integrated into AQL's main test runner.

## **7.3 Phased Implementation & Migration Plan**

### **Phase 1: Workspace Dependencies, Schema Migration & Invariant Gate (Day 1\)**

11. Merge required Python packages into AQL's `pyproject.toml` and lock via `uv lock && uv sync`.  
12. Create `data/ledgers/options_brier_ledger.db` (git-ignored, WAL-enabled) and run `portfolio_regime_monitor.py init` followed by `portfolio_manager.py init-book` to seed the 6,000-share Low-Basis Core (`MSFT`, `TSLA`, `AMZN`, `NFLX`) and High-Basis Wheel (`ANET`, `ARM`) tables.  
13. Run `uv run pytest -v tests/options_wheel/test_strategy_invariants.py` inside AQL's test suite and verify all 18 tax, § 1092 QCC, Escrow, basis-floor, and Brier auto-calibration invariants pass offline.

### **Phase 2: Adapter Wiring to AQL Data & Research Suite (Days 2–3)**

14. Connect `analytics.py` OHLCV and corporate-calendar lookups to AQL's existing price fetcher/cache utilities (eliminating redundant 6-month OHLC downloads during twice-daily scans).  
15. Execute `portfolio_manager.py calibrate-tiers --years 5` and `optimize_vrp_delta_surface.py --years 5 --apply-db` to populate empirical 99th-percentile 5-day jump metrics, `[Tier A, Tier B, Tier C]` JSON arrays, Hybrid `35/35/42/49` DTEs, and the dynamic 3.0% Core Escrow watermark in SQLite.

### **Phase 3: Unified Streamlit UI & Discord / Gemini Bot Integration (Days 3–4)**

16. Mount the three options tabs (*Live VRP & Brier Telemetry*, *Tax-Equivalence Roll & Wheel Evaluator*, *2D Delta × VRP Surface Optimizer*) into AQL's Streamlit entrypoint (or `aql-options-ui` script entrypoint in `pyproject.toml`).  
17. Register `/options` slash commands and the 4 Gemini Python tools in AQL's bot/agent runner; test `/options eod-scan force_all:True` and `/options ask` in a staging Discord channel.

### **Phase 4: Mac mini M4 Production Scheduling, Tailscale & Offsite Backup (Day 5\)**

18. Deploy on the home residential-IP **Mac mini M4** (wired Gigabit Ethernet \+ 600VA UPS), binding Streamlit exclusively to the **Tailscale** interface (`100.x.y.z:8501`).  
19. Configure `CRON_TZ=America/New_York` jobs for **10:30 AM ET** (`--session morning`), **3:00 PM ET** (`--session afternoon`), **12:00 PM ET** on NYSE early-close holidays, **Saturday 11:30 AM ET** (`weekend-report`), and a nightly `sqlite3 options_brier_ledger.db ".backup ..."` cloud snapshot.  
20. Execute **Wave 1 (Tier A only)** initial Sell-to-Open entries per the `calibrate-tiers` rollout schedule, leaving Wave 2 (+10/+14 days) and Wave 3 (+20/+28 days) staggered.