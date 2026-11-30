# ============================================================
# content_fetcher.py — 用 Jina AI Reader 抓取文章完整內文
#
# Jina AI Reader 的原理：
# 你把任何網址丟給它，它回傳乾淨的 Markdown 純文字
# 完全免費，無需 API Key，對大多數公開網頁有效
#
# 使用方式：https://r.jina.ai/{原始網址}
# 例如：https://r.jina.ai/https://www.trendforce.com/news/xxx
#
# 限制：
#   - 付費牆後面的內容抓不到（只會拿到登入頁）
#   - 有 rate limit，每篇之間要等一下
#   - 失敗時回傳空字串，不中斷主流程
# ============================================================

import re
import requests
import logging
import time
from bs4 import BeautifulSoup
from config import SEC_USER_AGENT

logger = logging.getLogger(__name__)

JINA_BASE_URL = "https://r.jina.ai/"
JINA_HEADERS  = {
    "Accept":     "text/plain",   # 要求回傳純文字，不是 HTML
    "User-Agent": "Mozilla/5.0 (compatible; IndustryRadar/1.0)",
}

# 每篇文章抓取後等待的秒數（避免觸發 rate limit）
JINA_DELAY_SECONDS = 2

# 抓回來的內文最多保留幾個字（太長 Groq 會超出 context window）
MAX_CONTENT_LENGTH = 3000

# Jina 暫時性錯誤（逾時、429、5xx）重試一次前要等的秒數
JINA_RETRY_DELAY_SECONDS = 5

# 直接抓原網頁（不經 Jina）時用的瀏覽器 User-Agent
DIRECT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
}

# 這些網域跳過 Jina、直接抓原網頁。
# tomshardware.com：Jina 自 2026-11-06 起對匿名使用者回 403 AbuseAlleviationError，
# 導致 Tom's 全文抓取歸零；直接抓網頁則正常。
DIRECT_FETCH_DOMAINS = ("tomshardware.com",)

# 付費牆文章只保留導言時，附在內文最後的標記。
# classify_completeness() 看到它就標成 partial，不會誤標 full。
PAYWALL_NOTE = "[付費牆：此來源僅提供導言，非全文]"

# DIGITIMES 付費牆的特徵：單獨一行 LOGIN、Register for FREE、requires paid subscription
_DIGITIMES_PAYWALL_RE = re.compile(
    r'^\s*LOGIN\s*$|Register for FREE|requires paid subscription',
    re.IGNORECASE | re.MULTILINE,
)
# DIGITIMES 內文結束後的側欄起點（之後都是推薦連結）
_DIGITIMES_TAIL_RE = re.compile(r'^\s*Picks for you\s*$', re.IGNORECASE | re.MULTILINE)

# Markdown 連結 [文字](網址)，用來把連結換成純文字再量長度
_MD_LINK_TEXT_RE = re.compile(r'\[([^\]]*)\]\([^)]*\)')

# 直接抓網頁時要丟掉的網站樣板段落
_DIRECT_BOILERPLATE_RE = re.compile(
    r"Download the Tom's Hardware app|Get Tom's Hardware's best news"
    r"|straight to your inbox|Sign up to receive|Follow Tom's Hardware",
    re.IGNORECASE,
)


_JINA_META_RE   = re.compile(r'^(Title|URL Source|Published Time|Markdown Content):.*$', re.MULTILINE)
_NAV_LINK_RE    = re.compile(r'^\s*\[.+?\]\(.+?\)\s*$')
_BULLET_LINK_RE = re.compile(r'^\s*\*\s*\[.+?\]\(.+?\)\s*$')  # * [text](url) 純 bullet 連結
_MULTI_LINK_RE  = re.compile(r'\[.*?\]\(.*?\)')                # 用於計算行內連結數
_IMAGE_RE       = re.compile(r'!\[.*?\]\(.*?\)')
_NOISE_KEYWORDS = re.compile(
    r'Advertisement|\s+AD\b|SUBSCRIBE|Sign in|My account|Skip to main content'
    r'|Trending Issues|AspenCore|MULTIMEDIA|EVENT\+'
    # Footer / site chrome
    r'|Share this article|Related stories|Popular Keywords'
    r'|Member Center|SIGN OUT|NEXTPLATFORM AD|cnv\.asp',
    re.IGNORECASE,
)
# Footer labels that appear as standalone lines ("Categories", "Tags", "Companies")
_FOOTER_EXACT_RE = re.compile(
    r'^\s*(Categories|Tags|Companies)\s*$',
    re.IGNORECASE,
)
# DIGITIMES realtime-news sidebar trigger
_REALTIME_NEWS_RE = re.compile(r'REALTIME\s+NEWS', re.IGNORECASE)
# Login / paywall form keywords
_LOGIN_KW_RE = re.compile(
    r'Email address|\bPassword\b|Keep me signed in|\bSign in\b'
    r'|Create account|Enterprise first-time login|Forgot password',
    re.IGNORECASE,
)
_INLINE_EMPTY_LINK_RE = re.compile(r'!?\[\]\([^)]*\)')  # [](url) 或 ![](url)
_ANY_LINK_RE          = re.compile(r'\[.+?\]\(.+?\)')   # 行內是否含有連結（非空）


def _paragraph_link_density_filter(lines: list[str]) -> list[str]:
    """
    段落級連結密度過濾：將行切成段落，
    若段落有 ≥4 非空行且 >60% 含有 [text](url)，整段丟棄。
    針對 EE Times 類型的 promo block（文字行 + 連結行交替）。
    """
    result   = []
    paragraph = []

    def _flush(para: list[str]) -> None:
        non_empty = [l for l in para if l.strip()]
        if len(non_empty) >= 4:
            link_lines = sum(1 for l in non_empty if _ANY_LINK_RE.search(l))
            if link_lines / len(non_empty) > 0.6:
                return  # 高密度段落，整段捨棄
        result.extend(para)

    for line in lines:
        if line.strip() == '':
            _flush(paragraph)
            paragraph = []
            result.append(line)
        else:
            paragraph.append(line)
    _flush(paragraph)
    return result


def _remove_realtime_news_blocks(lines: list[str]) -> list[str]:
    """
    Remove DIGITIMES "REALTIME NEWS" sidebar blocks.
    From the trigger line, remove everything until 2+ consecutive empty lines
    or a long paragraph (>100 chars), whichever comes first.
    """
    result: list[str] = []
    i = 0
    while i < len(lines):
        if _REALTIME_NEWS_RE.search(lines[i]):
            i += 1
            consecutive_empty = 0
            while i < len(lines):
                stripped = lines[i].strip()
                if not stripped:
                    consecutive_empty += 1
                    if consecutive_empty >= 2:
                        break
                    i += 1
                elif len(stripped) > 100:
                    break
                else:
                    consecutive_empty = 0
                    i += 1
        else:
            result.append(lines[i])
            i += 1
    return result


def _remove_login_blocks(lines: list[str]) -> list[str]:
    """
    Remove login / paywall form blocks.
    When 3+ login-keyword lines are found in a contiguous window (separated only by
    blank lines or short non-keyword lines), the entire window is dropped.
    A long paragraph (>100 chars) or 3+ consecutive non-keyword lines ends the window.
    """
    result: list[str] = []
    i = 0
    while i < len(lines):
        if not _LOGIN_KW_RE.search(lines[i]):
            result.append(lines[i])
            i += 1
            continue

        j = i
        login_count = 0
        consecutive_non_login = 0
        while j < len(lines):
            stripped = lines[j].strip()
            if _LOGIN_KW_RE.search(lines[j]):
                login_count += 1
                consecutive_non_login = 0
                j += 1
            elif not stripped:
                j += 1  # blank lines don't break the window
            elif len(stripped) > 100:
                break   # real paragraph ends the window
            else:
                consecutive_non_login += 1
                if consecutive_non_login >= 3:
                    break
                j += 1

        if login_count >= 3:
            i = j   # drop the block
        else:
            result.extend(lines[i:j])
            i = j
    return result


def _clean_jina_content(raw: str) -> str:
    # 0. inline 清除空 markdown 連結 [](url) / ![](url)
    text = _INLINE_EMPTY_LINK_RE.sub('', raw)

    # 1. Jina meta header
    text = _JINA_META_RE.sub('', text)

    # 2. 導航列：連續 ≥3 行純連結的區塊整段移除
    lines  = text.splitlines()
    result = []
    buffer = []
    for line in lines:
        if _NAV_LINK_RE.match(line):
            buffer.append(line)
        else:
            if len(buffer) < 3:
                result.extend(buffer)
            buffer = []
            result.append(line)
    if len(buffer) < 3:
        result.extend(buffer)

    # 2b. 段落級連結密度過濾（EE Times 類型 promo block）
    result = _paragraph_link_density_filter(result)

    # 3. DIGITIMES REALTIME NEWS 側邊欄整段移除
    result = _remove_realtime_news_blocks(result)

    # 4. 登入 / 付費牆表單整段移除
    result = _remove_login_blocks(result)

    # 5. 廣告/噪訊關鍵字 + 頁尾 label + bullet 連結 + 多連結行 + 圖片 markdown
    cleaned = []
    for line in result:
        if _NOISE_KEYWORDS.search(line):
            continue
        if _FOOTER_EXACT_RE.match(line):
            continue
        if _BULLET_LINK_RE.match(line):
            continue
        if len(_MULTI_LINK_RE.findall(line)) >= 3:
            continue
        cleaned.append(_IMAGE_RE.sub('', line))

    text = '\n'.join(cleaned)

    # 6. 連續空行壓縮
    text = re.sub(r'\n{3,}', '\n\n', text).strip()

    # 7. 清理後內容不足 50 字視為無效
    if len(text) < 50:
        return ''
    return text


def classify_completeness(full_content: str, summary: str = "") -> str:
    """
    Classify how complete an article's content is.
    - full:          full_content >= 500 chars (real article body)
    - partial:       full_content 50–499 chars (paywall truncation),
                     or any content carrying PAYWALL_NOTE (lead paragraph only)
    - headline_only: full_content absent or < 50 chars
    """
    if PAYWALL_NOTE in (full_content or ""):
        return "partial"   # 付費牆只拿到導言，不論長短都不算全文
    length = len((full_content or "").strip())
    if length >= 500:
        return "full"
    if length >= 50:
        return "partial"
    return "headline_only"


def _fetch_sec_content(url: str) -> str:
    """
    SEC EDGAR 文件直接用 requests 抓取純文字
    必須使用 config.py 裡設定的 SEC_USER_AGENT，
    格式：「IndustryRadar your@email.com」
    SEC 會拒絕不符合格式的 User-Agent
    """
    sec_headers = {
        "User-Agent": SEC_USER_AGENT,
        "Accept":     "text/html, text/plain",
    }
    try:
        resp = requests.get(url, headers=sec_headers, timeout=20)
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "lxml")
        for tag in soup(["script", "style", "table"]):
            tag.decompose()

        text  = soup.get_text(separator="\n", strip=True)
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        text  = "\n".join(lines)

        if len(text) < 100:
            logger.warning(f"SEC 內文過短（{len(text)} 字）：{url}")
            return ""

        logger.info(f"SEC 內文抓取成功：{len(text)} 字")
        return text[:MAX_CONTENT_LENGTH]

    except Exception as e:
        logger.error(f"SEC 文件抓取失敗：{e} | URL: {url}")
        return ""


def _extract_digitimes(text: str) -> str:
    """
    DIGITIMES 專用清理：
    - 去掉文章標題（# 開頭）之前的導覽列、廣告連結
    - 去掉 "Picks for you" 之後的推薦側欄
    - 有付費牆時只保留標題與導言，並附上 PAYWALL_NOTE
      （2026-11 檢查：69 篇裡 68 篇是付費文章，網站只給一句導言）
    免費文章（沒有付費牆特徵）保留完整內文。
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("# "):
            lines = lines[i:]
            break
    body = "\n".join(lines)

    tail = _DIGITIMES_TAIL_RE.search(body)
    if tail:
        body = body[:tail.start()]

    paywall = _DIGITIMES_PAYWALL_RE.search(body)
    if not paywall:
        return body.strip()

    kept = []
    for line in body[:paywall.start()].splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            kept.append(stripped)                      # 標題
        else:
            plain = _MD_LINK_TEXT_RE.sub(r"\1", stripped).strip()   # [文字](網址) → 文字
            if len(plain) >= 80:
                kept.append(plain)                     # 導言段落（作者、日期、連結行都短於 80 字）
    if not kept:
        return ""
    return "\n\n".join(kept + [PAYWALL_NOTE])


def _fetch_direct(url: str) -> str:
    """
    不經 Jina，直接抓原網頁 HTML，取出正文段落（<p>、<h2>、<h3>）。
    正文容器依序找：#article-body（Tom's Hardware）→ <article> → <main> → 整頁。
    失敗回傳空字串。
    """
    try:
        resp = requests.get(url, headers=DIRECT_HEADERS, timeout=20)
        resp.raise_for_status()
    except Exception as e:
        print(f"      ↳ 直接抓取失敗：{type(e).__name__} {str(e)[:120]}")
        return ""

    soup = BeautifulSoup(resp.text, "lxml")
    for tag in soup(["script", "style", "aside", "figure", "nav", "footer", "form"]):
        tag.decompose()
    container = (
        soup.select_one("#article-body")
        or soup.find("article")
        or soup.find("main")
        or soup
    )

    parts = []
    for el in container.find_all(["p", "h2", "h3"]):
        text = el.get_text(" ", strip=True)
        if el.name in ("h2", "h3"):
            if 3 <= len(text) <= 150:
                parts.append(f"## {text}")
            continue
        if len(text) < 40 or _DIRECT_BOILERPLATE_RE.search(text):
            continue
        parts.append(text)

    content = "\n\n".join(parts).strip()
    if len(content) < 100:
        print(f"      ↳ 直接抓取內文過短（{len(content)} 字）")
        return ""
    return content


def _fetch_jina(url: str) -> str:
    """
    用 Jina AI Reader 抓取內文。逾時、429、5xx 等暫時性錯誤重試一次。
    失敗（含 403 封鎖）回傳空字串，並印出原因（Actions 日誌看得到）。
    """
    jina_url = f"{JINA_BASE_URL}{url}"
    for attempt in (1, 2):
        try:
            resp = requests.get(jina_url, headers=JINA_HEADERS, timeout=20)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt == 1:
                print(f"      ↳ Jina HTTP {resp.status_code}，{JINA_RETRY_DELAY_SECONDS} 秒後重試")
                time.sleep(JINA_RETRY_DELAY_SECONDS)
                continue
            if resp.status_code >= 400:
                print(f"      ↳ Jina HTTP {resp.status_code}：{resp.text[:120].strip()}")
                return ""
            content = _clean_jina_content(resp.text.strip())
            if len(content) < 100:
                print(f"      ↳ Jina 內文過短（{len(content)} 字），可能是付費牆")
                return ""
            return content
        except requests.exceptions.Timeout:
            if attempt == 1:
                print(f"      ↳ Jina 逾時，{JINA_RETRY_DELAY_SECONDS} 秒後重試")
                time.sleep(JINA_RETRY_DELAY_SECONDS)
                continue
            print("      ↳ Jina 重試後仍逾時")
            return ""
        except Exception as e:
            print(f"      ↳ Jina 抓取失敗：{type(e).__name__} {str(e)[:120]}")
            return ""
        finally:
            # 不管成功失敗，都等一下再繼續（避免觸發 rate limit）
            time.sleep(JINA_DELAY_SECONDS)
    return ""


def fetch_full_content(url: str) -> str:
    """
    抓取單篇文章的完整內文

    順序：
      1. SEC EDGAR → 專屬抓取函式
      2. DIRECT_FETCH_DOMAINS（Tom's Hardware）→ 直接抓網頁
      3. 其他 → Jina；Jina 失敗就改直接抓網頁
      4. DIGITIMES 另外清理導覽列，付費牆文章只留導言並標記

    Returns:
        乾淨的純文字（最多 MAX_CONTENT_LENGTH 字），失敗時回傳空字串
    """
    if "sec.gov" in url:
        return _fetch_sec_content(url)

    if any(domain in url for domain in DIRECT_FETCH_DOMAINS):
        content = _fetch_direct(url)
        time.sleep(1)   # 對原網站客氣一點
    else:
        content = _fetch_jina(url)
        if not content:
            print("      ↳ 改用直接抓取原網頁")
            content = _fetch_direct(url)

    if content and "digitimes.com" in url:
        content = _extract_digitimes(content)

    return content[:MAX_CONTENT_LENGTH] if content else ""


def batch_fetch(articles: list[dict]) -> list[dict]:
    """
    批次抓取一批文章的完整內文

    Args:
        articles: save_article 格式的文章清單

    Returns:
        同一份清單，每筆新增 full_content 欄位
    """
    total = len(articles)
    for i, article in enumerate(articles):
        url   = article.get("url", "")
        title = article.get("title", "")[:50]

        print(f"   🌐 [{i+1}/{total}] 抓取內文：{title}...")
        content = fetch_full_content(url)

        if content:
            article["full_content"] = content
            print(f"      ✅ 抓到 {len(content)} 字")
        else:
            article["full_content"] = ""
            print(f"      ⚠️  無法抓取（付費牆或逾時）")

    return articles