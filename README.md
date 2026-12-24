# Prop-Firm Drawdown & Daily Loss Simulator

**Live demo:** https://purpledgetrading.github.io/prop-firm-drawdown-simulator/
**By:** [PURPLEDGE TECHNOLOGIES LTD (PurplEdge)](https://purpledge.io) · MIT License

> **Educational & analytical math tool only — not investment advice, investment marketing, or portfolio management.**
>
> **כלי חישוב לימודי ואנליטי בלבד — אינו מהווה ייעוץ השקעות, שיווק השקעות או ניהול תיקי השקעות.**

Futures evaluation accounts usually come with two hard limits: a **max drawdown floor** and often a **daily loss limit**. The same trades can pass under one drawdown model and fail under another. This tool runs one trade sequence through all three common models side by side:

| Model | How the floor moves |
|---|---|
| **Static** | Fixed at `starting balance − max drawdown`. Never moves. |
| **End-of-Day (EOD) trailing** | At each session close it rises to `highest closing balance − max drawdown`. Never falls. |
| **Intraday trailing** | Follows the highest equity seen at any moment, including open-trade highs (`mfe`). It can rise in the middle of a trade. |

An optional **Daily Loss Limit** is checked against the balance at the start of each session. An optional **trail lock** caps how high a trailing floor can go (many rule sets stop trailing at the starting balance).

For every run you get:

- breach step, day and reason (drawdown floor or daily limit)
- peak equity, final balance, max drop from peak
- floor progression after every trade
- remaining buffer (to the floor, and capped by the daily limit for the next session)
- **max risk per trade**: the largest whole-tick stop that keeps equity strictly above the floor after *N* consecutive full losses, for a chosen contract and size, after costs

## Files

| File | What it is |
|---|---|
| `index.html` | Self-contained bilingual (English / עברית) calculator with a live SVG chart of equity vs. the drawdown floor. No external requests, no cookies, no trackers. |
| `drawdown_simulator.py` | The same engine in pure Python 3 (standard library only, `decimal.Decimal` math). Library + CLI. |
| `test_drawdown_simulator.py` | `unittest` suite (49 tests): static, EOD, intraday, daily limit, risk sizing, precision, validation, CLI. |
| `LICENSE` | MIT, © 2026 PURPLEDGE TECHNOLOGIES LTD. |

## Use it in the browser

Open `index.html`, or use the [live demo](https://purpledgetrading.github.io/prop-firm-drawdown-simulator/). Add `?lang=he` for Hebrew.

Trade sequence format: **one line per session (day)**, commas between trades, and each trade is `pnl` or `pnl:mfe:mae`:

```
600, -250
400, -900
1200:1500:300, -700
```

`mfe` and `mae` are the best and worst open P&L reached during the trade, written as positive amounts. Leave them out if you only have closed results.

## Use it from Python

```bash
python drawdown_simulator.py --preset 50K --type compare --sequence "600,-250;400,-900;1200:1500:300,-700"
python drawdown_simulator.py --preset 100K --type intraday --instrument MES --contracts 2 --losses 4 --json
```

```python
from drawdown_simulator import AccountRules, Trade, simulate, max_safe_risk, TICK_VALUES

rules = AccountRules("50000", "2000", "intraday", daily_loss_limit="1000", trail_lock="50000")
res = simulate(rules, [Trade("500", day=1, mfe="1500"), Trade("-1000", day=1)])

print(res.breached, res.breach_step, res.breach_reason)   # True 2 max_drawdown
print(res.floor_progression)                              # [48000, 49500, 49500]
print(max_safe_risk("2000", TICK_VALUES["ES"]).ticks)     # 159
```

## Conventions

These are spelled out so results can be reproduced:

1. All money math is exact (`Decimal` in Python, integer cents in the browser).
2. **Touching a limit is a breach** (`equity <= floor`).
3. Within one trade the order is conservative: the open-trade high (`mfe`) is applied first, which can raise an intraday floor. Then the low (`mae`, if any) is tested, then the close.
4. If a breach happens on an open-trade low, the account is treated as flattened at that low.
5. The simulation stops at the first breach.
6. "Remaining buffer" assumes the next trade starts a fresh session, so it is `min(balance − floor, daily limit)`.
7. The 50K / 100K / 150K presets are **illustrative only** and are not tied to any specific provider. Rules differ between providers and change over time, so always check the current rules of your own account.

## Run the tests

```bash
python -m unittest discover -v
```

## License

MIT © 2026 [PURPLEDGE TECHNOLOGIES LTD](https://purpledge.io) (ח.פ. 517382255). See [LICENSE](LICENSE).

---

*Educational & analytical math tool only — not investment advice, investment marketing, or portfolio management.*
*כלי חישוב לימודי ואנליטי בלבד — אינו מהווה ייעוץ השקעות, שיווק השקעות או ניהול תיקי השקעות.*
