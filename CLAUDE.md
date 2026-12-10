# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Industry Radar** — An automated semiconductor industry intelligence system. It scrapes articles from 11 sources daily, enriches non-junk articles with full-text via Jina AI, scores every article with a zero-API rule-based scorer, stores results in SQLite, and sends a weekly evidence pack (a structured Markdown file, mailed as an attachment) for a downstream AI (with web search) to analyze. All orchestration runs on GitHub Actions.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run daily collection pipeline (scrape → dedupe → rule-score → save → fetch full text for non-junk)
python pipeline_collect.py

# Run weekly evidence pack generation (query DB → render markdown → mail as attachment)
python pipeline_digest.py

# Preview the evidence pack without mailing it. It still writes digests/{date}.md —
# git restore or delete that file after checking, so it isn't committed by mistake
python pipeline_digest.py --dry-run

# Build the pack for a past week: the window ends at the Taiwan Monday on or before
# the given date (Taiwan), e.g. to regenerate or preview an earlier evidence pack.
# Without --dry-run this also mails the pack; add --dry-run to only preview it
python pipeline_digest.py --date YYYY-MM-DD
python pipeline_digest.py --date YYYY-MM-DD --dry-run

# Debug SEC EDGAR API
python debug_sec.py

# Run offline tests (pytest is a dev-only dependency, not installed by any workflow)
pip install -r requirements-dev.txt
python -m pytest tests
```

**One-off maintenance scripts** (not run by any workflow; run manually when needed):

```bash
# Backfill rule_score / is_junk for historical articles that predate rule_scorer.py
# (used once when rule-based scoring was introduced; safe to re-run — always dry-run first)
python backfill_rule_score.py --dry-run
python backfill_rule_score.py

# Re-clean full_content for existing DB rows using the current content_fetcher
# cleaning rules (run again after tightening the Jina cleanup regexes, so
# historical rows benefit from the new rules too, not just newly scraped ones)
python clean_existing_content.py
```

**Required environment variables:**
```bash
SEC_USER_AGENT="IndustryRadar your@email.com"   # Required by SEC EDGAR API
EMAIL_SENDER=...                    # Gmail address
EMAIL_PASSWORD=...                  # 16-char Gmail App Password
EMAIL_RECEIVERS=...                 # Comma-separated recipients
```

In GitHub Actions, these are set as repository secrets. There are no LLM API keys anywhere in this project — scoring and filtering are pure Python string/keyword rules (`rule_scorer.py`), and `pipeline_digest.py` does not call any LLM either.

## Architecture

### Data Pipeline

```
scraper.py (11 sources)
    → deduplicator.py (title-similarity dedup, batch + cross-day)
    → rule_scorer.py (is_junk + score_by_rules — pure keyword rules, no API call)
    → database.py (SQLite: data/industry_radar.db)
    → content_fetcher.py (Jina AI r.jina.ai/{url}, only for non-junk articles)
    → pipeline_digest.py (Evidence Pack markdown, mailed as .md attachment)
```

### Key Modules

- **`config.py`** — Single source of truth: WATCHLIST (19 tickers; 17 have a `sec_cik` — KLAC added 2026-12-10 — while `000660.KS` and `005930.KS` have none), email settings, per-source scraping params, the Evidence Pack thresholds (`EVIDENCE_FULL_TEXT_THRESHOLD`, `EVIDENCE_SUMMARY_THRESHOLD`, `EVIDENCE_FULL_TEXT_CHARS`, `EVIDENCE_HIGH_MAX`, `EVIDENCE_HIGH_MAX_NON_FULL`, `EVIDENCE_PARTIAL_SCORE_CAP`, `EVIDENCE_SOURCE_PRIORITY`, `EVIDENCE_STALE_GRACE_DAYS`), and the scorer's `WATCH_COMPANIES` / `GOVERNANCE_KEYWORDS` (regex lists — edit `WATCH_COMPANIES` when holdings change).
- **`scraper.py`** — Fetches from SemiAnalysis (RSS, `https://newsletter.semianalysis.com/feed`), TrendForce (HTML scrape), SEC EDGAR (official API, 8-K/10-Q), DIGITIMES / Semiconductor Engineering / EE Times / Tom's Hardware (RSS, keyword-filtered with `_is_relevant()` on title + summary), ServeTheHome / Next Platform / Fabricated Knowledge (RSS, unfiltered). Each fetcher returns a list of dicts with `title`, `url`, `summary`, `source_type`, etc. The RSS fetchers and `fetch_trendforce` also take an optional `stats: dict | None = None`; when given, they fill it with the `collect_runs` fields (`status`, `error_msg`, `http_status`, `redirect_to`, `raw_count`, `passed_filter`, `returned`, `feed_newest_published`, `feed_oldest_published`) without changing the returned list. `_feed_meta()` derives these from a feedparser result: error if `http_status >= 400` or the feed has 0 entries (feedparser never raises on network/HTTP errors, so this is the only way to tell "fetch failed" from "feed empty"); redirects are not errors. feedparser's actual redirect behavior is pinned by `tests/test_feedparser_redirect.py` (301/302/307 → `status` is the redirect code; 308 → `status` 200; `href` is always the final URL, so `redirect_to` is based on `href`). `MAX_ARTICLES_PER_SOURCE` is 100 (10 until 2026-11-30, which dropped most DIGITIMES/Tom's articles every day; 50 until 2026-12-10, still truncating DIGITIMES at 53–55 on some days; `tests/test_fetch_stats.py` and `tests/test_trendforce.py` pin it back to 10 with an autouse fixture). Keyword-filtered fetchers keep iterating past `MAX_ARTICLES_PER_SOURCE` only to count `passed_filter` — nothing is appended and no request is made after the cap. Note: `fetch_seeking_alpha()` also exists in this file but is **not** wired into `pipeline_collect.py` — it's dead code left over from an earlier source list.
  - **TrendForce** (`fetch_trendforce(known_urls=None)`) scrapes list pages 1 and 2 of `TRENDFORCE_NEWS_URL` (page 2's URL is parsed from page 1's "Next Page" link; if page 2 fails, page 1's results are still returned). Each page holds 5 chronological posts plus a curated carousel; both are kept (list pages are fetched with `_get_with_retry()`, one retry on timeout/connection error), and only links matching `TRENDFORCE_ARTICLE_URL_RE` (`/news/YYYY/MM/DD/slug/`) count as articles, so category and pagination pages are never collected. URLs are stored exactly as in the page's `href` (no normalization). `published` is the date in the URL, which is a Taiwan date. There is no keyword filter (TrendForce relies on `rule_score` tiering instead), and `MAX_ARTICLES_PER_SOURCE` does not apply — two pages are the hard limit. URLs in `known_urls` are skipped before the per-article summary request. For `collect_runs`: a page-1 request failure, or page 1 parsing to 0 candidates (an HTML redesign still returns HTTP 200), is `status=error`; a page-2 failure or 0 candidates on page 2 stays `ok` with the reason in `error_msg`.
- **`scraper_twstock.py`** — `fetch_tw_revenue_all()`, Taiwan monthly-revenue data (FinMind API). Bypasses rule scoring and Jina entirely (`skip_ai=True` in `pipeline_collect.py`'s source list); gets a fixed `rule_score=10, is_junk=0` when backfilled or written directly.
- **`deduplicator.py`** — `deduplicate_by_title()` (within-batch) and `filter_against_db_titles()` (cross-day, vs. recent DB titles) both use `difflib.SequenceMatcher` title-similarity (threshold 0.6). Both functions exempt articles via `_is_exempt()` and let them through unconditionally: either `source_type in TITLE_SIMILARITY_EXEMPT_SOURCES` (`sec_edgar`, `tw_revenue`), or a title matching one of `config.py`'s `TITLE_SIMILARITY_EXEMPT_PATTERNS` (regexes anchored at the start of the title via `re.match`; currently only `^\[Insights\] Memory Spot Price Update:` — a weekly TrendForce series whose consecutive titles score 0.47–0.74 against each other and were being dropped as duplicates). The exempt sources' titles are formatted strings (`[8-K] {company} — {date}`, `[月營收] {company} {year}年{month}月 ...`), not prose, so two *different* filings/months naturally score high on character similarity and would otherwise be misdetected as duplicates. Real dedup for exempt articles comes from `database.py`'s URL uniqueness (SEC accession numbers are unique per filing; pattern-exempt series rely on this alone) and, for `tw_revenue`, `tw_revenue_exists()` (year+month uniqueness).
- **`rule_scorer.py`** — Zero-API rule-based scorer, two functions:
  - `is_junk(title, source_type) -> bool` — an *exclusion* classifier (not a scorer). Five rules, any hit → junk: **A** (title has `$` plus an off/save/deal/discount phrase, unless it also mentions billion/million/trillion/acquisition/merger/partnership — those are business news, not a sale), **C** (contains " review", unless "under review"/"in review"/"reviewing"), **D** (contains "prime day"), **E** (hands-on / best of / buying guide / msrp / now just / all-time low / giveaway), **F** (title mixes a consumer-product word — rtx/ryzen/gaming/motherboard/etc. — with a transaction word — price/deal/sale/cheap/etc.). `sec_edgar` and `tw_revenue` are exempt (`JUNK_EXEMPT_SOURCES`) — their titles are formatted strings, not prose. Validated against ~3,900 pre-2026-08-17 Haiku-scored articles: exclusion misfire rate (junk flagged but Haiku had scored it ≥7) is 0.26% (1/383).
  - `score_by_rules(title, source_type) -> int` (1–10) — `SOURCE_BASE[source_type]` (a per-source prior, e.g. `sec_edgar`/`semianalysis`=7 down to `toms_hardware`/`serve_the_home`=3) plus up to +4 for keyword hits — `POSITIVE_KEYWORDS` (substring match: HBM, DRAM, CoWoS, capex, 8-K, etc.) and `POSITIVE_WORD_KEYWORDS` (whole-word regex: memory / glut / spot price / pricing / tariff / export control / CEO / TrendForce etc., added 2026-11-30 because market-signal titles were landing in the low tiers), both sharing the +4 cap — plus `WATCH_COMPANY_BONUS` (+2, once) if `watch_company_hits()` matches `config.WATCH_COMPANIES` (NVIDIA/Huang, Micron, TSMC, SK Hynix, KLA, Broadcom, Google, Samsung, Intel, AMD, AWS; these names were removed from the positive lists on 2026-12-10, where 'sk hynix' + 'hynix' double-counted) and `GOVERNANCE_BONUS` (+1) for `GOVERNANCE_KEYWORDS` (investigation, subpoena, smuggling, testimony, hearing, SEC, …), outside the +4 cap — minus up to −4 for `NEGATIVE_KEYWORDS` hits (review, rtx, gaming, deal, etc.), then hard-capped to ≤3 if the title trips `_hard_cap_hit()` (a stricter, older $-plus-deal/review/prime-day check kept only for the numeric score, separate from `is_junk`'s five rules).
- **`content_fetcher.py`** — Calls `https://r.jina.ai/{url}` to get clean Markdown text (one retry on timeout/429/5xx). SEC docs use direct requests + BeautifulSoup instead. Domains in `DIRECT_FETCH_DOMAINS` (`tomshardware.com` — Jina has returned 403 `AbuseAlleviationError` for it since 2026-11-06) skip Jina and use `_fetch_direct()` (requests + BeautifulSoup paragraphs from `#article-body` / `<article>` / `<main>`); any other URL falls back to `_fetch_direct()` when Jina fails. DIGITIMES content goes through `_extract_digitimes()`: nav before the `# ` title and the "Picks for you" sidebar are dropped, and paywalled articles (`LOGIN` / `Register for FREE` / `requires paid subscription`) keep only title + lead plus `PAYWALL_NOTE`, which `classify_completeness()` always classifies as `partial`. Failure reasons are printed (visible in Actions logs). Rate-limited to 2s between Jina calls (`JINA_DELAY_SECONDS`). Truncates to 3000 chars (`MAX_CONTENT_LENGTH`) to keep DB rows and the evidence pack a reasonable size. Only called for articles where `is_junk` is `False` — junk articles never get a Jina request.
- **`database.py`** — SQLite with auto-migration (`ALTER TABLE` for new columns). Deduplication by URL (`INSERT OR IGNORE`). `update_rule_score(url, rule_score, is_junk)` and `update_full_content(url, full_content)` are the write paths used by the current pipeline (they touch only `rule_score`/`is_junk`/`full_content`, never `ai_score`/`ai_summary`). `get_urls_by_source(source_type)` returns the set of stored URLs for one source (used to pass `known_urls` to `fetch_trendforce`). `save_collect_runs(rows)` writes one collect run's per-source stats in one transaction; on failure it logs and returns `False` instead of raising. Main read query: `get_recent_articles(days=7, min_score=None, include_junk=False, min_rule_score=None, since_utc=None, until_utc=None)` — `since_utc` (inclusive) / `until_utc` (exclusive) are UTC `'YYYY-MM-DD HH:MM:SS'` strings compared against `created_at`; when `since_utc` is given, `days` is ignored. `include_junk=False` by default excludes `is_junk=1` rows; `min_score` is legacy (Haiku-era `ai_score` filter, `(ai_score >= N OR ai_score IS NULL)` — confusing semantics, not used by `pipeline_digest.py` anymore, kept only for backward compatibility).
- **`pipeline_collect.py`** — Orchestrates daily run: `init_db()` → for each of the 11 sources: fetch (TrendForce is called with `known_urls=get_urls_by_source("trendforce")`) → URL-dedupe (`article_exists`) → drop articles whose `published` is more than `MAX_ARTICLE_AGE_DAYS` (14) days old (`_is_stale()`; unparseable dates are kept; not applied to `sec_edgar` / `tw_revenue`) → collect non-`tw_revenue` articles into one batch → cross-day title dedupe (`filter_against_db_titles`) → batch-internal title dedupe (`deduplicate_by_title`) → save to DB → run `is_junk`/`score_by_rules` on every article and write `rule_score`/`is_junk` (`ai_score`/`ai_summary` stay `NULL` for all new articles) → Jina-fetch full text only for `not is_junk` articles → `update_full_content` → `classify_completeness` per article. Every run also writes one `collect_runs` row per source (all rows share one `run_at`), in a `finally` so rows are saved even if the batch step crashes. Per-source counts: `after_url_dedup` (after `article_exists`), `after_title_dedup` (after both title-dedupe passes; `NULL` for `tw_revenue`, which skips them), `inserted`. `sec_edgar` / `tw_revenue` fetchers don't take `stats`; `_count_only()` records only `raw_count = returned = len(articles)`.
- **`pipeline_digest.py`** — `_period_bounds()` computes a half-open window `[period_start, period_end)` in Taiwan time: `period_end` is Monday 00:00 (Taiwan) of the reference week (Taiwan today by default — except that on a Taiwan Sunday the default reference is the next day, so a Sunday run produces the week ending at the coming Monday 00:00; or `--date YYYY-MM-DD`, which never gets the Sunday shift), and `period_start = period_end − DIGEST_DAYS` (7 days). Both are converted to UTC strings `since_utc` / `until_utc` and passed to `get_recent_articles(since_utc=..., until_utc=...)` (junk excluded by default), so consecutive weekly windows tile without gaps regardless of cron delay. Then `render_evidence_pack()` builds a Markdown document with: 台股月營收 section, SEC Filings section, and a "情報" section. The score used there is `_rule_score()`: it **recomputes** `score_by_rules(title, source_type)` at digest time (so scorer/watchlist changes apply to the next pack without backfilling the DB column; `tw_revenue`/`sec_edgar` keep the stored value), then caps it at `EVIDENCE_PARTIAL_SCORE_CAP` (6) when `content_completeness != 'full'` and the title hits no `WATCH_COMPANIES`. `_tier_split(articles, period_start)` returns `(high, mid, low, stale)`: **舊聞** = articles whose original date (earlier of URL date and RSS date, Taiwan) is more than `EVIDENCE_STALE_GRACE_DAYS` before the period start (title-only list at the end); the rest are sorted by score, then full content first, then `EVIDENCE_SOURCE_PRIORITY`, then newer — **高訊號** = the first `EVIDENCE_HIGH_MAX` (20) with score `>= EVIDENCE_FULL_TEXT_THRESHOLD`, at most `EVIDENCE_HIGH_MAX_NON_FULL` (6) of them without full content (full_content embedded up to `EVIDENCE_FULL_TEXT_CHARS` after `_clean_embedded()` drops the TrendForce "About TrendForce News" sidebar and turns markdown headings into bold; falls back to summary + "⚠️ 無全文"), **中訊號** = high-tier overflow first, then `>= EVIDENCE_SUMMARY_THRESHOLD` (summary only, truncated to 300 chars), **低訊號** (below that, one-line title only) — plus a stats section: a 來源健康 block first (`database.get_source_health()` over `collect_runs` + article completeness in the same window; ⚠️ for fetch errors, a feed whose newest entry is > 14 days old, > 70% of non-junk articles with no content (not checked for `sec_edgar`/`tw_revenue`/`semianalysis`), or 0 inserted all period (not checked for `sec_edgar`/`tw_revenue`)), then per-source counts, `content_completeness` distribution, `rule_score` distribution. The SEC section heading states it only covers the watchlist's 8-K/10-Q (full filings are in Signal-Filings). Writes `digests/{date}.md`, where `{date}` is `period_end` (the Taiwan Monday). `--print-period-end` prints only that date (used by `digest.yml` to check whether this period's pack already exists). Without `--dry-run` it also writes `digests/latest.json` (date, file, GitHub/raw URLs, period) so downstream readers don't guess the filename. With `--dry-run`, prints the first 80 lines + line/char counts and skips mailing, but still writes `digests/{date}.md` (restore or delete it afterwards so it isn't committed by mistake). Without it, calls `send_email(md_path, stats)`, which mails the `.md` file as an attachment (not inlined HTML) with a plain-text summary body — the evidence pack is raw material for a downstream AI to read, not a human-facing report.
- **`backfill_rule_score.py`** — One-off script: reads every row in `articles`, computes `is_junk`/`score_by_rules` (or fixed `rule_score=10, is_junk=0` for `tw_revenue`), writes all of them back with a single connection + `executemany` + one commit. Used once to backfill historical rows collected before `rule_scorer.py` existed; supports `--dry-run` to check the junk ratio before writing.
- **`clean_existing_content.py`** — One-off script: re-runs `content_fetcher._clean_jina_content()` against every existing `full_content` row (skipping `sec_edgar`/`tw_revenue`, which aren't Jina-sourced), to retroactively apply cleanup-regex improvements to already-stored content. Not called by any pipeline or workflow; rerun manually whenever the Jina cleaning rules change.

### GitHub Actions

- **Alerts (`ci_notify.py`)**: `collect.yml` runs `python ci_notify.py check-daily` after the collect step (emails `EMAIL_RECEIVERS` with subject `⚠️ Signal-Source ...` if the latest `collect_runs` has an error source, 0 inserted in total, or a non-exempt source with ≥ 3 new non-junk articles all `headline_only`). Both workflows run `python ci_notify.py failure "<job>"` under `if: failure()`. Alert-mail failures only print a warning and never fail the job.

- **`collect.yml`**: Runs `pipeline_collect.py` on two crons, `23 23 * * *` (Taiwan 07:23) and `23 11 * * *` (Taiwan 19:23). GitHub's scheduler starts scheduled runs 5–24 hours late (Actions API, Nov–Dec 2026: the job itself takes 2–10 minutes, so the delay is queueing), and UTC 00:00 is the busiest slot. A guard step skips the run if `git log` shows a `每日情報更新` commit to the DB within the last 16 hours (only visible when it is HEAD, since checkout is shallow); `workflow_dispatch` always runs. Then it commits `data/industry_radar.db` back to the repo. Env: only `SEC_USER_AGENT`. Requires `contents: write` permission.
- **`digest.yml`**: Triggered mainly by `workflow_run` when `📡 每日情報收集` (`collect.yml`) completes successfully, plus a backup cron `17 16 * * 0` (UTC Sunday 16:17 = Taiwan Monday 00:17) and `workflow_dispatch`. A `concurrency: weekly-digest` group serializes runs. It first runs `python pipeline_digest.py --print-period-end`; unless the run is a manual dispatch, it skips everything if `digests/{period_end}.md` already exists. Net effect: the pack is produced right after Sunday's collect (Taiwan Sunday afternoon), instead of waiting for the Monday cron, which GitHub delayed 3–6 hours in Oct–Nov 2026 (the 11-30 pack landed at 06:42 Taiwan, after the downstream 05:00 read). Each daily collect completion still starts this workflow, which exits after the existence check. It mails the evidence pack (env `EMAIL_SENDER`/`EMAIL_PASSWORD`/`EMAIL_RECEIVERS`) and commits `digests/{date}.md` back to the repo (`git add -f digests/` — deliberately *not* `data/`, to avoid racing `collect.yml`'s DB commit). Requires `contents: write` permission.

### Database Schema (SQLite)

Table `collect_runs` (one row per source per collect run, for source-health checks): `id`, `run_at` (UTC, same format as `created_at`), `source_type`, `status` (`ok`/`error`), `error_msg`, `http_status`, `redirect_to` (final URL, only when it differs from the configured one), `raw_count` (feed entries / TrendForce unique list-page articles), `passed_filter` (`_is_relevant()` passes over the whole feed; `NULL` for unfiltered sources), `returned` (fetcher output after the cap), `after_url_dedup`, `after_title_dedup`, `inserted`, `feed_newest_published` / `feed_oldest_published` (UTC; TrendForce uses the Taiwan date in the URL at 00:00+08:00). Created by `init_db()` with `CREATE TABLE IF NOT EXISTS`.

Table `articles`: `id`, `source_type`, `ticker`, `filing_type`, `title`, `url` (UNIQUE), `summary`, `full_content`, `ai_score`, `ai_summary`, `source`, `published`, `created_at`, `content_completeness`, `rule_score`, `is_junk`.

- **`ai_score` / `ai_summary`** — Haiku-era historical data, frozen. Contains a large number of fallback values (`ai_score = 5`) from periods when the Groq/Haiku API failed; semantically unreliable, kept only for retrospective comparison. The current pipeline never writes to these two columns for new articles — they stay `NULL`.
- **`rule_score` / `is_junk`** — The current scoring path, written by `rule_scorer.py` via `pipeline_collect.py` (and backfilled for historical rows by `backfill_rule_score.py`). `is_junk` is `0`/`1` (SQLite has no boolean). All new logic (deduplication exemptions, digest tiering, full-text fetch gating) reads these two columns, never `ai_score`.

## Key Design Decisions

- **Zero-LLM by design:** Neither scoring nor evidence-pack generation calls any LLM API. The evidence pack is structured raw material meant for a downstream AI conversation (one with web-search capability) to read and judge — not a human-facing analysis report. This system's job is collection, noise filtering, and tiered layout; judgment is deliberately left to whatever reads the evidence pack afterward.
- **Free-tier services only:** Jina AI (free reader API), SEC EDGAR (public API), RSS feeds — plus a pure-Python rule-based scorer with no API dependency at all.
- **Database in git:** `data/industry_radar.db` is committed after each collection run — no external DB needed.
- **Fail-safe design:** Errors in any single source or article don't abort the pipeline; failures are logged and skipped.
- **Korean stocks (SK Hynix, Samsung) have no SEC CIK** — they're in WATCHLIST for reference but skipped in SEC EDGAR fetching (no equivalent "per-ticker RSS" source is currently wired in — see the `fetch_seeking_alpha()` note above).
- **Evidence pack tiering** (`EVIDENCE_FULL_TEXT_THRESHOLD = 7`, `EVIDENCE_SUMMARY_THRESHOLD = 4` in `config.py`) replaces the old single `AI_SCORE_THRESHOLD` digest filter: instead of dropping low-score articles from the weekly output entirely, every non-junk article is kept and placed into one of three tiers (full text / summary / title-only) by `rule_score`, so the downstream reader sees the full picture with signal strength made explicit rather than pre-filtered away.


## Branch 規則

- `dev` 是預設 branch，也是唯一在運作的 branch。GitHub Actions（collect.yml、digest.yml）只在 `dev` 上執行，bot 每天把 DB commit 回 `dev`。
- Cloud session 只推到 session 被允許的 branch，不要嘗試推其他 branch，也不要用 API 繞過限制。如果允許的 branch 不是 `dev`，完成後由使用者建立 PR，合併到 `dev`。
- PR 不能包含 `data/industry_radar.db` 的變更（二進位檔，合併時選錯一邊就會被舊版本覆蓋）。需要修改 DB 時，另外寫腳本，由使用者在本機、在 UTC 12:00～23:00 之間執行。
- `main` 已經存檔為 tag `archive/main-2026-03-27`（commit 49af4ec），不要重新建立 `main`。
