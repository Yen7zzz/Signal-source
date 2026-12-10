# 離線測試：2026-12-10 這批修正（維修清單 v2）
#   SC-2 持股／治理加分、SC-1 只有導言的分數上限與高訊號層名額、
#   SS-10 舊聞、SS-12 嵌入全文整理、SF-7 latest.json、網址日期

import json

import pipeline_digest as pd
import rule_scorer


def _art(title, src="digitimes", cc="full", url="", published="", **kw):
    a = {"title": title, "source_type": src, "content_completeness": cc,
         "url": url, "published": published, "summary": ""}
    a.update(kw)
    return a


# ── SC-2：持股／關注公司 +2、治理類詞 +1 ─────────────────────
def test_watch_company_and_governance_bonus():
    plain = rule_scorer.score_by_rules("Fujifilm expands slurry plant", "toms_hardware")
    nvda = rule_scorer.score_by_rules("Jensen Huang accused of ‘willful blindness’ over testimony", "toms_hardware")
    assert nvda >= plain + 3
    assert rule_scorer.watch_company_hits("KLA beats estimates") == ["KLAC"]
    assert rule_scorer.watch_company_hits("Kla-dee-da") == []
    assert rule_scorer.watch_company_hits("AMD says memory shortages could curb server growth") == ["AMD"]


def test_hynix_not_double_counted():
    # 'sk hynix' 與 'hynix' 以前同時算正面關鍵字；現在只算一次持股加分
    a = rule_scorer.score_by_rules("SK Hynix plans new plant", "eetimes")
    b = rule_scorer.score_by_rules("Kioxia plans new plant", "eetimes")
    assert a - b == rule_scorer.WATCH_COMPANY_BONUS - 1   # kioxia 是一般正面關鍵字 +1


def test_hard_cap_still_applies():
    assert rule_scorer.score_by_rules("Nvidia RTX 5090 review", "toms_hardware") <= rule_scorer.HARD_CAP_SCORE


# ── SC-1：只有導言的分數上限、高訊號層名額 ─────────────────
def test_partial_capped_unless_watch_company():
    capped = _art("Memory prices stabilize as glut eases, capex shortage capacity", cc="partial")
    kept = _art("Samsung memory prices stabilize as glut eases, capex capacity", cc="partial")
    assert pd._rule_score(capped) <= pd.EVIDENCE_PARTIAL_SCORE_CAP
    assert pd._rule_score(kept) > pd.EVIDENCE_PARTIAL_SCORE_CAP


def test_high_tier_quota_and_non_full_limit(monkeypatch):
    monkeypatch.setattr(pd, "EVIDENCE_HIGH_MAX", 4)
    monkeypatch.setattr(pd, "EVIDENCE_HIGH_MAX_NON_FULL", 1)
    arts = [_art(f"Item {i}", cc=("partial" if i < 3 else "full"), _score=9) for i in range(6)]
    high, mid, low, stale = pd._tier_split(arts)
    assert len(high) == 4
    assert sum(a["content_completeness"] != "full" for a in high) == 1
    # 溢出的排在中訊號層最前面
    assert mid[0]["_score"] == 9 and len(mid) == 2


def test_tie_break_prefers_full_and_primary_source():
    d = _art("Same score DIGITIMES", src="digitimes", cc="full", _score=8)
    t = _art("Same score TrendForce", src="trendforce", cc="full", _score=8)
    p = _art("Same score partial TrendForce", src="trendforce", cc="partial", _score=8)
    high, _, _, _ = pd._tier_split([p, d, t])
    assert [a["title"] for a in high] == ["Same score TrendForce", "Same score DIGITIMES", "Same score partial TrendForce"]


# ── SS-10：舊聞 ─────────────────────────────────────────────
def test_stale_uses_earlier_of_url_and_rss_date():
    # DIGITIMES 網址日期 11/26、RSS 日期 11/29：以網址日期為準 → 早於 11/30 − 2 天 → 舊聞
    old = _art("Old DIGITIMES", url="https://www.digitimes.com/news/a20261126PD200/x.html",
               published="Sat, 29 Nov 2026 02:00:00 GMT", _score=7)
    fresh = _art("Fresh", url="https://www.digitimes.com/news/a20261201PD200/x.html", _score=7)
    undated = _art("Undated", _score=7)
    high, mid, low, stale = pd._tier_split([old, fresh, undated], "2026-11-30")
    assert stale == [old]
    assert fresh in high and undated in high


def test_url_date_ignores_year_month_slug():
    assert pd._url_date("https://arstechnica.com/ai/2026/12/10-times-x/") == ""
    assert pd._url_date("https://www.trendforce.com/news/2026/12/02/news-x/") == "2026-12-02"


# ── SS-12：嵌入全文整理 ───────────────────────────────────────
def test_clean_embedded_demotes_headings_and_cuts_sidebar():
    text = "Intro\n## Key Takeaways\nBody\n### About TrendForce News\nsidebar junk"
    out = pd._clean_embedded(text)
    assert "**Key Takeaways**" in out
    assert "sidebar" not in out
    assert not any(line.startswith("#") for line in out.splitlines())


# ── SF-7：latest.json ────────────────────────────────────────
def test_write_latest_json(tmp_path, monkeypatch):
    monkeypatch.setattr(pd, "LATEST_JSON", str(tmp_path / "latest.json"))
    pd._write_latest_json("2026-12-07", "2026-11-30", "2026-12-06", "digests/2026-12-07.md")
    info = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))
    assert info["date"] == "2026-12-07"
    assert info["file"] == "digests/2026-12-07.md"
    assert info["raw_url"].endswith("/dev/digests/2026-12-07.md")
