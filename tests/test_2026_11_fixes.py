# 離線測試：2026-11-30 這批修正（重試、舊文過濾、評分關鍵字、來源健康區塊）

from datetime import datetime, timezone

import requests

import pipeline_collect
import pipeline_digest
import rule_scorer
import scraper


# ── TrendForce 列表頁逾時重試一次 ────────────────────────────
def test_get_with_retry_retries_once_on_timeout(monkeypatch):
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if len(calls) == 1:
            raise requests.exceptions.ReadTimeout("slow")
        return "ok"

    monkeypatch.setattr(scraper.requests, "get", fake_get)
    monkeypatch.setattr(scraper.time, "sleep", lambda s: None)
    assert scraper._get_with_retry("https://www.trendforce.com/news/") == "ok"
    assert len(calls) == 2


def test_get_with_retry_raises_after_second_failure(monkeypatch):
    def fake_get(url, **kw):
        raise requests.exceptions.ConnectTimeout("down")

    monkeypatch.setattr(scraper.requests, "get", fake_get)
    monkeypatch.setattr(scraper.time, "sleep", lambda s: None)
    try:
        scraper._get_with_retry("https://www.trendforce.com/news/")
    except requests.exceptions.ConnectTimeout:
        pass
    else:
        raise AssertionError("應該把第二次的例外往外丟")


# ── 發布超過 14 天的舊文不收 ─────────────────────────────────
def test_is_stale():
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    assert not pipeline_collect._is_stale("Mon, 23 Nov 2026 04:08:29 GMT", now)
    assert pipeline_collect._is_stale("Thu, 13 Aug 2026 10:00:00 +0000", now)
    assert not pipeline_collect._is_stale("2026-11-27", now)      # TrendForce 網址日期格式
    assert pipeline_collect._is_stale("2026-10-01", now)
    assert not pipeline_collect._is_stale("", now)                # 沒有日期 → 照收
    assert not pipeline_collect._is_stale("not a date", now)      # 解析不了 → 照收


# ── 評分：價格／供需／政策類詞加分，且整字比對 ────────────────
def test_market_signal_titles_reach_high_tier():
    cases = [
        ("Memory shortage could ease years earlier than RAM makers claim — TrendForce says "
         "RAM pricing will stabilize in 2027 and drop in 2028", "toms_hardware"),
        ("US warns of memory glut as Samsung, SK Hynix expand", "digitimes"),
        ("Bank of Korea flags risks to memory chip boom", "digitimes"),
        ("[Insights] Memory Spot Price Update: DDR4, DDR3 Bear the Brunt of Weak Consumer Demand",
         "trendforce"),
    ]
    for title, src in cases:
        assert rule_scorer.score_by_rules(title, src) >= 7, title


def test_word_keywords_do_not_match_inside_words():
    # 'bank' 不應命中、'nvidiaish' 這種拼字不應命中 'nvidia'
    base = rule_scorer.SOURCE_BASE["digitimes"]
    assert rule_scorer.score_by_rules("Bankers meet in Taipei", "digitimes") == base
    assert rule_scorer.score_by_rules("Nvidiaish startup", "digitimes") == base


# ── 週報「來源健康」區塊 ──────────────────────────────────────
def test_source_health_flags_stale_errors_and_no_content():
    health = [
        {"source_type": "fabricated_knowledge", "runs": 7, "error_runs": 0, "last_error": None,
         "inserted": 0, "newest_published": "2026-08-13 00:00:00", "headline_only": 0, "total_articles": 0},
        {"source_type": "toms_hardware", "runs": 7, "error_runs": 0, "last_error": None,
         "inserted": 50, "newest_published": "2026-11-29 00:00:00", "headline_only": 50, "total_articles": 50},
        {"source_type": "trendforce", "runs": 7, "error_runs": 1, "last_error": "ReadTimeout(...)",
         "inserted": 30, "newest_published": "2026-11-29 00:00:00", "headline_only": 0, "total_articles": 30},
        {"source_type": "sec_edgar", "runs": 7, "error_runs": 0, "last_error": None,
         "inserted": 0, "newest_published": None, "headline_only": 0, "total_articles": 0},
        {"source_type": "eetimes", "runs": 7, "error_runs": 0, "last_error": None,
         "inserted": 12, "newest_published": "2026-11-29 00:00:00", "headline_only": 1, "total_articles": 12},
    ]
    out = "\n".join(pipeline_digest._render_source_health(health, "2026-11-29 16:00:00"))
    lines = {l.split("（")[1].split("）")[0]: l for l in out.splitlines() if l.startswith("- ")}
    assert lines["fabricated_knowledge"].startswith("- ⚠️") and "可能已停更" in lines["fabricated_knowledge"]
    assert lines["toms_hardware"].startswith("- ⚠️") and "抓不到內文 50/50" in lines["toms_hardware"]
    assert lines["trendforce"].startswith("- ⚠️") and "抓取失敗 1/7" in lines["trendforce"]
    assert lines["sec_edgar"].startswith("- ✅")      # SEC 本週沒申報是正常的
    assert lines["eetimes"].startswith("- ✅")


def test_source_health_empty():
    out = pipeline_digest._render_source_health([], None)
    assert "無 collect_runs 資料" in "\n".join(out)
