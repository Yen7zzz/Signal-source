# 離線測試：RSS 抓取失敗時在同一次執行內重試（2026-12 Next Platform 偶發 403 / 回傳非 RSS 內容）
# 用本機 http server 依序回傳預先排好的回應，不連外網
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import scraper

RSS = (
    b'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
    b"<item><title>a</title><link>http://example.com/a</link></item></channel></rss>"
)
OK = (200, "application/rss+xml", RSS)
FORBIDDEN = (403, "text/html", b"forbidden")
NOT_FOUND = (404, "text/html", b"gone")
# HTTP 200 但內容是網頁：feedparser 得到 0 條目 + SAXParseException（同 12-29 的錯誤）
HTML_PAGE = (200, "text/html; charset=UTF-8", b"<html><script>if (a && b < 1) {}</script></html>")


@pytest.fixture
def feed_server(monkeypatch):
    state = {"responses": [], "requests": 0, "sleeps": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            i = min(state["requests"], len(state["responses"]) - 1)
            state["requests"] += 1
            code, content_type, body = state["responses"][i]
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(scraper, "NEXT_PLATFORM_RSS", f"http://127.0.0.1:{server.server_address[1]}/feed")
    monkeypatch.setattr(scraper.time, "sleep", state["sleeps"].append)
    yield state
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("bad", [FORBIDDEN, HTML_PAGE])
def test_transient_failure_recovers(feed_server, bad):
    feed_server["responses"] = [bad, OK]
    stats = {}
    assert len(scraper.fetch_next_platform(stats=stats)) == 1
    assert stats["status"] == "ok"
    assert stats["error_msg"] is None
    assert feed_server["requests"] == 2


def test_persistent_failure_still_reported(feed_server):
    feed_server["responses"] = [FORBIDDEN]
    stats = {}
    assert scraper.fetch_next_platform(stats=stats) == []
    assert stats["status"] == "error"
    assert stats["error_msg"] == "HTTP 403"
    assert feed_server["requests"] == 1 + len(scraper.FEED_RETRY_DELAYS)
    assert feed_server["sleeps"] == list(scraper.FEED_RETRY_DELAYS)


def test_html_instead_of_rss_records_content_type(feed_server):
    feed_server["responses"] = [HTML_PAGE]
    stats = {}
    scraper.fetch_next_platform(stats=stats)
    assert stats["status"] == "error"
    assert "SAXParseException" in stats["error_msg"]
    assert "text/html" in stats["error_msg"]


@pytest.mark.parametrize("response", [OK, NOT_FOUND])
def test_no_retry_when_ok_or_gone(feed_server, response):
    feed_server["responses"] = [response]
    scraper.fetch_next_platform(stats={})
    assert feed_server["requests"] == 1
    assert feed_server["sleeps"] == []
