# Vinted Scout

Finds the best-priced listings on Vinted for things you want to resell (shoes, clothes,
accessories, trading cards and so on). **It never buys anything.** It just shows you the deals.

## How it decides what's a deal

For each search it pulls up to a few hundred current listings and filters out junk
(words you exclude, titles missing words you require). Then it works out the **typical
price**: the median after dropping the cheapest and dearest 10%. A listing counts as a
deal when it is at or below `deal_threshold` × the typical price. The default is 0.7,
which means at least 30% cheaper. Anything under 15% of the typical price is ignored,
because at that price it's usually a fake, a "box only" listing or bait.

Prices include Vinted's buyer-protection fee, not postage.

## Setup

You need Python 3.10 or newer. Nothing else to install.

```bash
cp watchlist.example.json watchlist.json   # then edit it
```

**Run it on your own computer** if Vinted ever starts refusing requests (403); it treats home connections more kindly than servers.

## Easiest way: double-click

Double-click **Start Vinted Scout (Windows).bat** or **Start Vinted Scout (Mac).command**
(on a Mac, the first time: right-click it, choose Open, then Open again). Type what to search for and
the window stays open with the results.

## Deal alerts in Discord

1. In Discord, open your server, then a channel's **Edit Channel → Integrations → Webhooks → New Webhook → Copy Webhook URL**.
2. Paste it between the quotes of `"discord_webhook": ""` in `watchlist.json`.
3. Double-click **Start Deal Alerts (Windows).bat** or **(Mac).command** and leave the window open.

You get a "watching" message straight away, then a post for each deal **listed on Vinted in the
last 3 hours** (change `max_age_hours`), each posted once, with when it was listed and the
seller's reviews.

### One thread per brand (Discord forum channel)

Make a **Forum** channel (e.g. `#vinted-deals`) and use a webhook from it. Vinted Scout then
creates a thread for each search the first time it has a deal ("Nike Dunk Low", "Arc'teryx
jacket"...) and posts every later deal for that search into the same thread, plus a
"📢 Vinted Scout" thread for status messages. With an ordinary text channel everything is
posted into that channel as before. Deleting a thread is fine: it's made again when needed.

## Keep it running when your computer is off (GitHub)

`.github/workflows/deal-alerts.yml` makes GitHub check Vinted every 30 minutes and post new
deals to Discord. This needs Vinted Scout in its own GitHub repository (this folder at the top).

1. In the repository on GitHub: **Settings → Secrets and variables → Actions → New repository
   secret**. Name it `DISCORD_WEBHOOK` and paste your Discord webhook link as the value.
2. **Actions** tab → **Deal alerts** → **Run workflow** for a first check. Discord gets a
   "watching" message; after that only new deals are posted.
3. To change what it searches, edit `watchlist.json` on GitHub (pencil icon) and commit.
   Keep `discord_webhook` empty there: the secret is used instead.

Private repositories get 2,000 free Actions minutes a month; a check takes about a minute, so
every 30 minutes fits. GitHub pauses schedules after 60 days with no commits to the repository:
re-enable them from the Actions tab if that happens.

## Use from a terminal

```bash
python3 vinted_scout.py scan                          # every search, deals printed
python3 vinted_scout.py scan --category "trading cards"
python3 vinted_scout.py scan --html report.html --csv deals.csv   # photo report + spreadsheet
python3 vinted_scout.py search "jordan 4" --min-price 40 --exclude kids "box only"
python3 vinted_scout.py watch --every 10              # re-check every 10 min, alert on NEW deals
```

`watch` remembers deals it has already shown you (`.seen_ids.json`). If you put a Discord
webhook URL in `settings.discord_webhook`, new deals are also posted to that Discord channel.

## Watchlist options

`settings`:

| key | meaning |
|---|---|
| `domain` | `www.vinted.co.uk`, `www.vinted.fr`, `www.vinted.de`, etc. |
| `deal_threshold` | 0.7 = flag listings at least 30% under the typical price |
| `pages` | pages of 96 listings per search (more pages = better typical price, slower) |
| `min_sample` | don't judge prices with fewer matching listings than this |
| `source` | `page` (default) reads Vinted's normal search page; `api` uses the old JSON API, which Vinted currently answers with 404 |
| `api_path` | path of that old API, only used with `source: api` |
| `max_age_hours` | alerts only post deals listed on Vinted within this many hours (default 3) |
| `delay_seconds` | pause between requests; keep it at 2 or more so Vinted doesn't block you |

Each search:

| key | meaning |
|---|---|
| `name`, `category`, `query` | label, your own group (shoes/cards…), the text typed into Vinted |
| `min_price` / `max_price` | price range passed to Vinted |
| `must_include` | every word must appear in the title or brand |
| `exclude` | skip titles containing any of these |
| `conditions` | any of `new_with_tags`, `new_without_tags`, `very_good`, `good`, `satisfactory` |
| `catalog_ids`, `brand_ids`, `size_ids` | Vinted's own filter ids (copy them from the URL after filtering on the site) |
| `deal_threshold`, `pages` | override the global values for this search |

Tips: keep queries specific ("nike dunk low panda", not "nike"). The typical price is only
useful when the listings are all the same kind of item. Use `size_ids` for shoes so one size's
price isn't compared with another's.

## Tests

```bash
python3 -m unittest discover -s tests
```

## A note on Vinted's rules

This reads Vinted's public search pages, the same ones you see in a browser, without logging in. Vinted's terms
don't welcome automated access, so keep the delay high and the searches few. Use it for your
own research, and expect it to need a tweak if Vinted changes their API.
