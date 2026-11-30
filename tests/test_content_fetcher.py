# 離線測試：content_fetcher 的直接抓取、DIGITIMES 付費牆裁切、完整度判定
# 不連網：requests.get 一律用 monkeypatch 換成假的回應

import content_fetcher as cf


class _FakeResp:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


_PARA = "This is a long enough paragraph about DRAM contract prices and HBM supply that should be kept. "

TOMS_HTML = f"""
<html><body><nav><p>{_PARA}nav</p></nav>
<div id="article-body">
  <p>{_PARA}one</p>
  <h2>Market outlook</h2>
  <p>{_PARA}two</p>
  <p>Get Tom's Hardware's best news and in-depth reviews, straight to your inbox.</p>
  <p>short</p>
</div></body></html>
"""

DIGITIMES_PAYWALLED = """中文網*   [繁體](https://www.digitimes.com/tw/)

CONNECT WITH US

# Huawei takes premium driving technology mainstream

[Scarlett Yu](https://www.digitimes.com/profiles/?id=136)

 Nov 29, 2026, 12:28 [0](https://www.digitimes.com/newsshow/comment.asp?x=1)

As competition surrounding intelligent-driving systems intensifies, China's automotive landscape is shifting...

 LOGIN

 Register for FREE

Picks for you

[Samsung hesitates](https://www.digitimes.com/news/a.html)
"""

DIGITIMES_FREE = """CONNECT WITH US

# Infineon adapts chips for humanoid robots

""" + (_PARA * 8) + """

Picks for you

[Other story](https://www.digitimes.com/news/b.html)
"""


def test_extract_digitimes_paywalled_keeps_title_and_lead_only():
    out = cf._extract_digitimes(DIGITIMES_PAYWALLED)
    assert out.startswith("# Huawei takes premium")
    assert "intelligent-driving systems" in out
    assert out.endswith(cf.PAYWALL_NOTE)
    for noise in ("CONNECT WITH US", "LOGIN", "Register for FREE", "Picks for you", "Scarlett Yu", "Nov 29"):
        assert noise not in out
    assert cf.classify_completeness(out) == "partial"


def test_extract_digitimes_free_article_keeps_body_and_drops_sidebar():
    out = cf._extract_digitimes(DIGITIMES_FREE)
    assert out.startswith("# Infineon")
    assert cf.PAYWALL_NOTE not in out
    assert "CONNECT WITH US" not in out
    assert "Picks for you" not in out
    assert cf.classify_completeness(out) == "full"


def test_classify_completeness_paywall_note_is_partial_even_if_long():
    long_text = ("x" * 2000) + "\n\n" + cf.PAYWALL_NOTE
    assert cf.classify_completeness(long_text) == "partial"


def test_fetch_direct_extracts_article_body(monkeypatch):
    monkeypatch.setattr(cf.requests, "get", lambda *a, **k: _FakeResp(TOMS_HTML))
    out = cf._fetch_direct("https://www.tomshardware.com/x")
    assert "one" in out and "two" in out
    assert "## Market outlook" in out
    assert "nav" not in out                    # 只取 #article-body
    assert "straight to your inbox" not in out # 樣板段落移除
    assert "short" not in out                  # 太短的段落移除


def test_toms_hardware_skips_jina(monkeypatch):
    calls = []

    def fake_get(url, *a, **k):
        calls.append(url)
        return _FakeResp(TOMS_HTML)

    monkeypatch.setattr(cf.requests, "get", fake_get)
    monkeypatch.setattr(cf.time, "sleep", lambda s: None)
    out = cf.fetch_full_content("https://www.tomshardware.com/pc-components/x")
    assert out
    assert calls == ["https://www.tomshardware.com/pc-components/x"]   # 沒有經過 r.jina.ai


def test_jina_403_falls_back_to_direct(monkeypatch):
    calls = []

    def fake_get(url, *a, **k):
        calls.append(url)
        if url.startswith(cf.JINA_BASE_URL):
            return _FakeResp("AbuseAlleviationError: blocked", status_code=403)
        return _FakeResp(TOMS_HTML)

    monkeypatch.setattr(cf.requests, "get", fake_get)
    monkeypatch.setattr(cf.time, "sleep", lambda s: None)
    out = cf.fetch_full_content("https://example.com/article")
    assert "one" in out
    assert calls[0].startswith(cf.JINA_BASE_URL) and calls[1] == "https://example.com/article"


def test_jina_503_retries_once(monkeypatch):
    responses = [_FakeResp("busy", 503), _FakeResp("Title: x\n\n" + _PARA * 3)]
    calls = []

    def fake_get(url, *a, **k):
        calls.append(url)
        return responses.pop(0)

    monkeypatch.setattr(cf.requests, "get", fake_get)
    monkeypatch.setattr(cf.time, "sleep", lambda s: None)
    out = cf.fetch_full_content("https://example.com/a")
    assert "DRAM contract prices" in out
    assert len(calls) == 2 and all(c.startswith(cf.JINA_BASE_URL) for c in calls)
