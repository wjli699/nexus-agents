# Trade Watch: reply-format feedback from the hub (2026-12-29)

Changes for the Trade Watch repo. The hub sends an app's `text` to
Telegram as is (plain text, no parse mode), so line layout is the app's
job. Nothing here needs a contract change.

## 1. One item per line for lists

Any list of stocks gets its own lines with a `•` bullet, never a
comma-joined line. Keep each line short enough that it doesn't wrap on a
phone (about 40 characters).

`/portfolio` today:

```
Largest: TSM 9% (-1.38% today), DELL 5% (+0.33% today), MU 4% (-4.32% today), ...
```

Proposed:

```
Portfolio $743,137 · today −$4,488 (−0.60%)
Stocks $315,188 (42%) · cash $427,948
Unrealized −$27,391 (−8.00%) on cost $342,579

Holdings (14):
• TSM   9%  −1.38%
• DELL  5%  +0.33%
• MU    4%  −4.32%
• SOXX  4%  −1.98%
• SKHY  3%  −3.58%
  … every holding, largest first
```

List **all** holdings, not just the top 5 (owner request, 2026-12-29).
14 rows of ~25 characters is about 400 characters, far under Telegram's
4096 limit. Only past ~80 holdings would it need to stop at the top N
and end with "… and N more". Update the `portfolio` command description
in the manifest to match ("…, every holding").

Column padding only lines up in a monospace font. Since 2026-12-29 the
hub supports `"format": "html"` (contract C1, guide section 5), so the
list can be a `<pre>` block with real columns:

```json
{"text": "<b>Portfolio</b> $743,137 · today −$4,488 (−0.60%)\n...\n<b>Holdings (14)</b>\n<pre>TSM   9%  −1.38%\nDELL  5%  +0.33%</pre>", "format": "html"}
```

Escape symbols and any other data with `html.escape(value, quote=False)`.

Same for `/movers`, `/signals`, `/suggestions`: one bullet each, with a
blank line between the header and the list. In `/suggestions`, split the
reason onto its own indented line:

```
2 open suggestions:
• #10 Dec 22 · CONSIDER ADDING LRCX $180.08
   hold 100 sh (2.4%), −3.9%; stop ~$155.35
• #11 Dec 22 · AVOID BUYING ANET $226.30
   sell signal, not held
```

## 2. `/ticker` for a held stock: one field per line

The hub now sends `/tsla` (any bare `/<symbol>`) to `ticker`. The owner
wants price, day change and the holding. Trade Watch already has the
data; it's packed into one line. Proposed:

```
MU $712.29 · today −$32.10 (−4.31%)

Holding: 40 sh
• Cost basis  $30,355 (avg $758.88)
• Value       $28,492 (3.8% of portfolio)
• Gain/loss   −$1,864 (−6.14%)
• Today       −$1,284

Signal: ▲ Strong buy 36d ago (Nov 04)
Trend bearish (DKQS) · GG 42.8 · +8% vs MA271
Stop: ATR $628.85
```

New fields: day change in dollars per share and for the position, and
total cost basis. The single-lot "Lots (1)" line can go when it repeats
the position.

Not held: keep `Not held.` after the price line.

## 3. Earlier notes, still open

- Don't put "Trade Watch" at the start of report text; the hub already
  labels it (the daily summary currently reads "Trade Watch: Trade Watch · …").
- Document the extra `/notify` responses in Trade Watch's integration notes.

## Contract change C1: built 2026-12-29

Optional `"format": "plain" | "html"` on command replies, previews,
reports and `/notify`. With `html` the hub sends Telegram
`parse_mode=HTML`. Rules and guarantees: guide section 5, "Text format".
