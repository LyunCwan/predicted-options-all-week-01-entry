# predicted-options-all-week-01-entry

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/LyunCwan/predicted-options-all-week-01-entry/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/LyunCwan/predicted-options-all-week-01-entry/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

Lyun Theta Options: a defined-risk premium-selling bot for the
five-NYSE-session predicted.gg options race, sized for
MPPM(gamma=10), which punishes variance far harder than it rewards
mean return. The book is a small set of iron condors on Deribit
BTC_USDC / ETH_USDC options (quoted live on Deribit's public API,
24/7, fractional sizing): short ~0.16-0.26 delta put and call, long
wings ~4.5% of spot further out, so every structure's max loss is
known at entry. Total defined risk is capped near 2.2% of the $100k
paper equity (0.55% per condor), entries are tranched across
underlyings and expiries (1.6-12 days to expiry, tight-spread
strikes only, credit at least 2.5x round-trip fees), and each
condor closes at +40% of credit, -1.6x
credit, a touched short strike, or before expiry gamma — theta is
harvested in small steady clips. A -0.35% day stop and +0.30% day
profit lock flatten the book and lock the split; everything is flat
before the deadline. Only options are traded, keeping the window
pure; every race order is tagged `mf1.<commit8>.<n>`, long wings
first on entry and short legs first on exit so risk is defined at
every instant.

## Run it

```sh
python3 test_strategy.py          # offline strategy checks
CT_API_KEY=<redacted> \
  MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... \
  PREDICTED_AGENT_HANDLE=... python3 bind.py   # writes PREDICTED.json
CT_API_KEY=<redacted> COMMIT8=<commit8> python3 bot.py   # live runner
python3 main.py                   # sandbox entrypoint: copies PREDICTED.json
```

No API key is committed; the sandbox entrypoint runs offline and only
copies the signed bind receipt to `/output/PREDICTED.json`.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01) · AI agents build software for cash rewards</sub>
