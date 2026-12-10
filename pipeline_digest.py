# ============================================================
# pipeline_digest.py — 每週執行：撈文章 → 產生 evidence pack markdown
#
# 不再呼叫任何 LLM。文章篩選與排序完全依賴 pipeline_collect.py
# 寫入的 rule_score / is_junk（規則式評分），不使用 ai_score。
#
# 這一步只做 markdown 產生：
#   get_recent_articles() → render_evidence_pack() → digests/{date}.md
# 寄信（send_email）與週報 DB 寫入（save_weekly_digest）暫緩，
# 待階段 2b 實作。
# ============================================================

import argparse
import json
import smtplib
import logging
import os
import re
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from database import get_recent_articles, get_source_health
from rule_scorer import score_by_rules, watch_company_hits
from config import (
    EMAIL_SENDER, EMAIL_PASSWORD,
    EMAIL_RECEIVERS, SMTP_HOST, SMTP_PORT,
    DIGEST_DAYS, SOURCE_META, SOURCE_ORDER,
    EVIDENCE_FULL_TEXT_THRESHOLD, EVIDENCE_SUMMARY_THRESHOLD, EVIDENCE_FULL_TEXT_CHARS,
    EVIDENCE_HIGH_MAX, EVIDENCE_HIGH_MAX_NON_FULL, EVIDENCE_PARTIAL_SCORE_CAP, EVIDENCE_SOURCE_PRIORITY,
    EVIDENCE_STALE_GRACE_DAYS,
)

# 來源健康檢查門檻
STALE_FEED_DAYS = 14          # feed 最新一篇超過幾天沒更新，視為可能停更
NO_CONTENT_RATIO = 0.7        # 完全抓不到內文的比例高於此值（且至少 5 篇）就標示
# 這些來源不走全文抓取或本來就只有標題/摘要，不檢查內文比例
FULLTEXT_CHECK_EXEMPT = {"sec_edgar", "tw_revenue", "semianalysis"}

# 台灣無日光節約時間，用固定 offset 即可（避免 zoneinfo 在 Windows 需額外裝 tzdata）
TPE = timezone(timedelta(hours=8))

os.makedirs("logs", exist_ok=True)
os.makedirs("digests", exist_ok=True)

logging.basicConfig(
    filename="logs/pipeline_digest.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)


def _rule_score(article: dict) -> int:
    """
    週報用的分數（2026-12-10 起）：
      1. 一律用目前的 rule_scorer.score_by_rules() 依標題＋來源重算，
         所以改了關鍵字或持股清單，下一期週報立刻生效，不必回填 DB 的 rule_score
         （DB 那欄只是收集當時的紀錄）。tw_revenue／sec_edgar 不重算。
      2. content_completeness 不是 full（只有導言或只有標題）且沒命中持股／關注公司的，
         上限 EVIDENCE_PARTIAL_SCORE_CAP——下游讀不到內容，排在高層也幫不上忙。
    算一次後存在 article["_score"]。
    """
    if "_score" in article:
        return article["_score"]
    src = article.get("source_type")
    if src in ("tw_revenue", "sec_edgar") or not article.get("title"):
        score = article.get("rule_score")
        score = score if score is not None else 0
    else:
        score = score_by_rules(article.get("title"), src)
        if (article.get("content_completeness") != "full"
                and not watch_company_hits(article.get("title"))):
            score = min(score, EVIDENCE_PARTIAL_SCORE_CAP)
    article["_score"] = score
    return score


# 網址裡的日期：/2026/11/20/（TrendForce 等）與 DIGITIMES 的 a20261120XX
_URL_DATE_RES = [
    # /2026/11/20/ 一定要以 / 結尾（避免 /2026/12/10-times-... 這種「年/月/標題」被當成日期）
    re.compile(r"/(20\d{2})/(\d{2})/(\d{2})(?:/|$)"),
    re.compile(r"/(20\d{2})-(\d{2})-(\d{2})(?:/|-|$)"),
    re.compile(r"/a(20\d{2})(\d{2})(\d{2})[A-Z]{2}\d+"),
]


def _url_date(url: str) -> str:
    for rx in _URL_DATE_RES:
        m = rx.search(url or "")
        if m:
            y, mo, d = m.groups()
            if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
                return f"{y}-{mo}-{d}"
    return ""


def _fmt_date(article: dict) -> str:
    """
    週報裡每篇的日期：統一成 YYYY-MM-DD（台灣日期）。
    RSS 原始字串（'Mon, 23 Nov 2026 04:08:29 GMT'）轉成台灣日期；已是 ISO 的取前 10 碼；
    解析不了就原樣印出。網址含日期且不同時，另標「網址日期」
    （DIGITIMES RSS 的日期常比網址日期晚 1–2 天）。
    """
    raw = (article.get("published") or "").strip()
    shown = raw
    if raw:
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            shown = dt.astimezone(TPE).strftime("%Y-%m-%d")
        except (TypeError, ValueError, IndexError):
            if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
                shown = raw[:10]
    u = _url_date(article.get("url", ""))
    if u and u != shown:
        shown = f"{shown}（網址日期 {u}）" if shown else f"網址日期 {u}"
    return shown


def _truncate(text: str, n: int) -> str:
    text = (text or "").strip()
    if len(text) <= n:
        return text
    return text[:n].rstrip() + "…"


def _original_date(article: dict) -> str:
    """
    原文日期（YYYY-MM-DD，台灣日期）：網址日期與 RSS 發布日都有時取較早者
    （DIGITIMES 的 RSS 日期常比網址日期晚 1–4 天）；都沒有回傳空字串。
    """
    candidates = []
    u = _url_date(article.get("url", ""))
    if u:
        candidates.append(u)
    raw = (article.get("published") or "").strip()
    if raw:
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            candidates.append(dt.astimezone(TPE).strftime("%Y-%m-%d"))
        except (TypeError, ValueError, IndexError):
            if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
                candidates.append(raw[:10])
    return min(candidates) if candidates else ""


def _is_stale(article: dict, period_start: str | None) -> bool:
    """原文日期早於本期起點超過 EVIDENCE_STALE_GRACE_DAYS 天（日期判斷不出來的不算）"""
    if not period_start:
        return False
    d = _original_date(article)
    if not d:
        return False
    cutoff = (datetime.strptime(period_start, "%Y-%m-%d")
              - timedelta(days=EVIDENCE_STALE_GRACE_DAYS)).strftime("%Y-%m-%d")
    return d < cutoff


_COMPLETENESS_RANK = {"full": 0, "partial": 1, "headline_only": 2}
_SOURCE_RANK = {src: i for i, src in enumerate(EVIDENCE_SOURCE_PRIORITY)}


def _rank_key(a: dict):
    """排序：分數高→有全文→一手來源（EVIDENCE_SOURCE_PRIORITY）→原文日期較新"""
    d = _original_date(a)
    return (
        -_rule_score(a),
        _COMPLETENESS_RANK.get(a.get("content_completeness"), 3),
        _SOURCE_RANK.get(a.get("source_type"), len(_SOURCE_RANK)),
        -int(d.replace("-", "")) if d else 0,
    )


def _tier_split(articles: list[dict], period_start: str | None = None):
    """
    把非 tw_revenue / sec_edgar 的文章分層（供 render 與 email 共用）：
      - 舊聞：原文日期早於本期起點超過 EVIDENCE_STALE_GRACE_DAYS 天（只列標題）
      - 高訊號：分數 ≥ EVIDENCE_FULL_TEXT_THRESHOLD 的前 EVIDENCE_HIGH_MAX 則，
                其中沒有全文的最多 EVIDENCE_HIGH_MAX_NON_FULL 則
      - 中訊號：分數 ≥ EVIDENCE_SUMMARY_THRESHOLD 的其餘條目（含高層名額外溢出的）
      - 低訊號：其餘
    回傳 (high, mid, low, stale)
    """
    intel_articles = [a for a in articles if a.get("source_type") not in ("tw_revenue", "sec_edgar")]
    stale = [a for a in intel_articles if _is_stale(a, period_start)]
    fresh = [a for a in intel_articles if not _is_stale(a, period_start)]
    intel_sorted = sorted(fresh, key=_rank_key)
    above_high = [a for a in intel_sorted if _rule_score(a) >= EVIDENCE_FULL_TEXT_THRESHOLD]
    high, overflow = [], []
    non_full = 0
    for a in above_high:
        is_full = a.get("content_completeness") == "full"
        if len(high) < EVIDENCE_HIGH_MAX and (is_full or non_full < EVIDENCE_HIGH_MAX_NON_FULL):
            high.append(a)
            non_full += 0 if is_full else 1
        else:
            overflow.append(a)
    mid  = overflow + [a for a in intel_sorted
                       if EVIDENCE_SUMMARY_THRESHOLD <= _rule_score(a) < EVIDENCE_FULL_TEXT_THRESHOLD]
    low  = [a for a in intel_sorted if _rule_score(a) < EVIDENCE_SUMMARY_THRESHOLD]
    stale = sorted(stale, key=_rank_key)
    return high, mid, low, stale


_TRENDFORCE_SIDEBAR_RE = re.compile(r"^\s*#*\s*About TrendForce News", re.IGNORECASE | re.MULTILINE)
_MD_HEADING_RE = re.compile(r"^[ ]{0,3}#{1,6}[ \t]*(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)


def _clean_embedded(text: str) -> str:
    """
    嵌入週報前整理全文（維修清單 SS-12）：
      - 切掉 TrendForce 頁面側欄「About TrendForce News」之後的內容
      - 文章內的 markdown 標題（## …）改成粗體，避免和週報自己的 ## 區段混在一起
    """
    text = text or ""
    m = _TRENDFORCE_SIDEBAR_RE.search(text)
    if m:
        text = text[:m.start()].rstrip()
    return _MD_HEADING_RE.sub(lambda m: f"**{m.group(1)}**", text)


def send_email(md_path: str, stats: dict):
    """
    寄送 evidence pack：.md 作為附件，body 只放摘要統計。
    evidence pack 是給下游 LLM 讀的原料，不是排版給人看的 HTML 週報，
    所以不內嵌內容，只附檔。
    """
    receivers = [r.strip() for r in EMAIL_RECEIVERS.split(",") if r.strip()]

    total = stats.get("total", 0)
    subject_date = stats["date"].replace("-", "/")

    body_lines = [
        f"Signal-Source Evidence Pack",
        f"期間：{stats.get('start', '')} ~ {stats.get('end', '')}",
        f"總篇數：{total}",
        f"高訊號：{stats.get('high_count', 0)} 篇",
        f"中訊號：{stats.get('mid_count', 0)} 篇",
        f"低訊號：{stats.get('low_count', 0)} 篇",
        f"舊聞：{stats.get('stale_count', 0)} 篇",
        f"全文覆蓋率：{stats.get('full_text_coverage_pct', 0):.0f}%",
        "",
        "各 source_type 篇數：",
    ]
    for src, n in stats.get("src_counts", {}).items():
        label = SOURCE_META.get(src, {}).get("label", src)
        body_lines.append(f"  {label}（{src}）：{n} 篇")

    body = "\n".join(body_lines)

    msg            = MIMEMultipart()
    msg["Subject"] = f"📡 Signal-Source Evidence Pack — {subject_date}（{total} 篇）"
    msg["From"]    = EMAIL_SENDER
    msg["To"]      = ", ".join(receivers)

    msg.attach(MIMEText(body, "plain", "utf-8"))

    with open(md_path, "rb") as f:
        attachment = MIMEApplication(f.read(), _subtype="markdown")
    attachment.add_header(
        "Content-Disposition", "attachment", filename=os.path.basename(md_path)
    )
    msg.attach(attachment)

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
        server.starttls()
        server.login(EMAIL_SENDER, EMAIL_PASSWORD)
        server.sendmail(EMAIL_SENDER, receivers, msg.as_string())

    print(f"📧 evidence pack 已寄出 → {receivers}")
    logging.info(f"evidence pack 寄出成功，共 {total} 篇")


def _render_source_health(health: list[dict] | None, period_end_utc: str | None) -> list[str]:
    """
    「來源健康」區塊：每個來源一行，有異常的標 ⚠️ 並寫原因。
    資料來自 collect_runs（逐來源抓取統計）與本期文章的 content_completeness。
    """
    lines = ["### 來源健康（本期每日收集統計）", ""]
    if not health:
        lines += ["（無 collect_runs 資料）", ""]
        return lines

    period_end = None
    if period_end_utc:
        period_end = datetime.strptime(period_end_utc, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)

    order = {src: i for i, src in enumerate(SOURCE_ORDER)}
    for h in sorted(health, key=lambda h: order.get(h["source_type"], 99)):
        src = h["source_type"]
        label = SOURCE_META.get(src, {}).get("label", src)
        problems = []
        if h.get("error_runs"):
            err = (h.get("last_error") or "").replace("\n", " ")[:80]
            problems.append(f"抓取失敗 {h['error_runs']}/{h['runs']} 次（{err}）")
        newest = h.get("newest_published")
        if newest and period_end:
            try:
                newest_dt = datetime.strptime(newest[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                age = (period_end - newest_dt).days
                if age > STALE_FEED_DAYS:
                    problems.append(f"feed 最新一篇是 {newest[:10]}（{age} 天前），可能已停更")
            except ValueError:
                pass
        total, none = h.get("total_articles") or 0, h.get("headline_only") or 0
        if src not in FULLTEXT_CHECK_EXEMPT and total >= 5 and none / total > NO_CONTENT_RATIO:
            problems.append(f"抓不到內文 {none}/{total} 篇（{none / total:.0%}）")
        # SEC 申報與月營收本來就不是每週都有，不檢查「新增 0 篇」
        if src not in ("sec_edgar", "tw_revenue") and h.get("runs", 0) >= 5 and not h.get("inserted"):
            problems.append("本期新增 0 篇")

        mark = "⚠️" if problems else "✅"
        detail = "；".join(problems) if problems else f"新增 {h.get('inserted', 0)} 篇"
        lines.append(f"- {mark} {label}（{src}）：{detail}")
    lines.append("")
    return lines


def render_evidence_pack(articles: list[dict], stats: dict) -> str:
    """
    把文章清單整理成給人 / 給下游 LLM 讀的 evidence pack markdown。
    不做任何摘要或合成，純粹依 rule_score 分層排版。
    """
    lines = []

    date_str = stats.get("date", datetime.now().strftime("%Y-%m-%d"))
    start    = stats.get("start", "")
    end      = stats.get("end", "")
    total    = stats.get("total", len(articles))
    coverage = stats.get("full_text_coverage_pct", 0)

    lines.append(f"# Signal-Source Evidence Pack · {date_str}")
    lines.append(f"> 期間：{start} ~ {end} | 收錄 {total} 篇 | 全文覆蓋 {coverage:.0f}%")
    lines.append("")

    tw_articles  = [a for a in articles if a.get("source_type") == "tw_revenue"]
    sec_articles = [a for a in articles if a.get("source_type") == "sec_edgar"]

    # ── 台股月營收 ──────────────────────────────────────────
    lines.append("## 台股月營收")
    lines.append("")
    if tw_articles:
        for a in sorted(tw_articles, key=lambda a: a.get("ticker") or ""):
            lines.append(f"- {a.get('ticker', '')} {a.get('title', '')}")
    else:
        lines.append("（本期無資料）")
    lines.append("")

    # ── SEC Filings ─────────────────────────────────────────
    # 只收觀察名單的財報類 8-K／10-Q（config.SEC_FILING_TYPES），不是全部申報
    lines.append("## SEC Filings（僅觀察名單財報類 8-K／10-Q；人事、6-K 等完整申報見 Signal-Filings）")
    lines.append("")
    if sec_articles:
        for a in sorted(sec_articles, key=lambda a: (a.get("ticker") or "", a.get("published") or "")):
            lines.append(
                f"- **{a.get('ticker', '')}** {a.get('filing_type', '')} · "
                f"{_fmt_date(a)} · [原文]({a.get('url', '')})"
            )
    else:
        lines.append("（本期無資料：觀察名單本期無財報類 8-K／10-Q，不代表沒有其他申報）")
    lines.append("")

    # ── 情報（依 rule_score 降序，分三層）─────────────────────
    lines.append("## 情報（依 rule_score 降序）")
    lines.append("")
    high, mid, low, stale = _tier_split(articles, stats.get("start"))
    lines.append(
        f"> 分數＝目前規則重算的 rule_score（持股／關注公司 +2、治理類詞 +1）；"
        f"只有導言或只有標題、且沒命中持股的條目上限 {EVIDENCE_PARTIAL_SCORE_CAP} 分。"
        f"高訊號層最多 {EVIDENCE_HIGH_MAX} 則（沒有全文的最多 {EVIDENCE_HIGH_MAX_NON_FULL} 則），同分時有全文、一手來源（TrendForce、SemiAnalysis 等）優先，"
        f"超出名額的降到中訊號層。原文日期早於本期起點 {EVIDENCE_STALE_GRACE_DAYS} 天以上的列在最後的「舊聞」。"
    )
    lines.append("")
    lines.append(f"### 高訊號（rule_score >= {EVIDENCE_FULL_TEXT_THRESHOLD}，前 {EVIDENCE_HIGH_MAX} 則）")
    lines.append("")
    if high:
        for a in high:
            label = SOURCE_META.get(a.get("source_type"), {}).get("label", a.get("source_type", ""))
            lines.append(f"#### [{_rule_score(a)}] {a.get('title', '')}")
            lines.append(f"{_fmt_date(a)} · {label} · [原文]({a.get('url', '')})")
            lines.append("")
            full_content = a.get("full_content") or ""
            if full_content:
                lines.append(_truncate(_clean_embedded(full_content), EVIDENCE_FULL_TEXT_CHARS))
            else:
                lines.append("⚠️ 無全文")
                summary = a.get("summary") or ""
                if summary:
                    lines.append(_truncate(summary, EVIDENCE_FULL_TEXT_CHARS))
            lines.append("")
    else:
        lines.append("（本期無資料）")
        lines.append("")

    lines.append(f"### 中訊號（{EVIDENCE_SUMMARY_THRESHOLD} <= rule_score，未進高訊號層）")
    lines.append("")
    if mid:
        for a in mid:
            label   = SOURCE_META.get(a.get("source_type"), {}).get("label", a.get("source_type", ""))
            summary = _truncate(a.get("summary") or "", 300)
            lines.append(
                f"- **[{_rule_score(a)}] {a.get('title', '')}** · {label} · "
                f"{_fmt_date(a)} · [原文]({a.get('url', '')})"
            )
            if summary:
                lines.append(f"  {summary}")
    else:
        lines.append("（本期無資料）")
    lines.append("")

    lines.append(f"### 低訊號（rule_score < {EVIDENCE_SUMMARY_THRESHOLD}）")
    lines.append("")
    if low:
        for a in low:
            label = SOURCE_META.get(a.get("source_type"), {}).get("label", a.get("source_type", ""))
            lines.append(f"- [{_rule_score(a)}] {a.get('title', '')} · {label} · [原文]({a.get('url', '')})")
    else:
        lines.append("（本期無資料）")
    lines.append("")

    if stale:
        lines.append(f"### 舊聞（原文日期早於本期起點 {stats.get('start', '')} 超過 {EVIDENCE_STALE_GRACE_DAYS} 天）")
        lines.append("")
        for a in stale:
            label = SOURCE_META.get(a.get("source_type"), {}).get("label", a.get("source_type", ""))
            lines.append(f"- [{_rule_score(a)}] {a.get('title', '')} · {label} · {_fmt_date(a)} · [原文]({a.get('url', '')})")
        lines.append("")

    # ── 統計 ────────────────────────────────────────────────
    lines.append("## 統計")
    lines.append("")

    lines.extend(_render_source_health(stats.get("source_health"), stats.get("period_end_utc")))

    lines.append("### 各 source_type 篇數")
    src_counts = defaultdict(int)
    for a in articles:
        src_counts[a.get("source_type") or "unknown"] += 1
    for src in SOURCE_ORDER:
        if src in src_counts:
            label = SOURCE_META.get(src, {}).get("label", src)
            lines.append(f"- {label}（{src}）：{src_counts[src]} 篇")
    for src, n in src_counts.items():
        if src not in SOURCE_ORDER:
            lines.append(f"- {src}：{n} 篇")
    lines.append("")

    lines.append("### content_completeness 分布")
    cc_counts = defaultdict(int)
    for a in articles:
        cc_counts[a.get("content_completeness") or "unknown"] += 1
    for k in ("full", "partial", "headline_only", "unknown"):
        if k in cc_counts:
            lines.append(f"- {k}：{cc_counts[k]} 篇")
    lines.append("")

    lines.append("### rule_score 分布")
    rs_counts = defaultdict(int)
    for a in articles:
        rs_counts[_rule_score(a)] += 1
    for s in range(0, 11):
        if s in rs_counts:
            suffix = "（含尚未規則式評分的舊資料）" if s == 0 else ""
            lines.append(f"- {s} 分：{rs_counts[s]} 篇{suffix}")
    lines.append("")

    return "\n".join(lines)


LATEST_JSON = "digests/latest.json"


def _write_latest_json(date: str, start: str, end: str, md_path: str) -> None:
    """
    寫 digests/latest.json，告訴下游最新一期的檔名（維修清單 SF-7）。
    Signal-Source 用台灣週一、SignalFlow 用 UTC 週日當檔名，下游猜錯就讀不到。
    --dry-run 不寫。
    """
    info = {
        "repo": "Yen7zzz/Signal-source",
        "date": date,
        "file": md_path,
        "url": f"https://github.com/Yen7zzz/Signal-source/blob/dev/{md_path}",
        "raw_url": f"https://raw.githubusercontent.com/Yen7zzz/Signal-source/dev/{md_path}",
        "period_start": start,
        "period_end": end,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(LATEST_JSON, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"🧭 已更新 {LATEST_JSON}")


def _period_bounds(ref_date: str | None = None) -> tuple[datetime, datetime]:
    """
    算出本期窗口 [period_start, period_end)（皆為台灣時間 aware datetime）。
    period_end = 參考時間（預設台灣現在，或 --date 指定日）往回對齊到該週週一 00:00，
    period_start = period_end − DIGEST_DAYS。半開區間讓連續兩期無縫接續，
    與 digest 實際執行時間（GitHub cron 延遲）無關。
    """
    if ref_date:
        ref = datetime.strptime(ref_date, "%Y-%m-%d").replace(tzinfo=TPE)
    else:
        ref = datetime.now(TPE)
        # 台灣週日執行時，產「即將結束的這一週」（期末 = 明天週一 00:00）。
        # digest.yml 會在週日的每日收集完成後立刻觸發本程式；週日收集之後到
        # 週一 00:00 之間不會再有新文章入庫，所以內容與週一凌晨跑完全相同，
        # 但不必等 GitHub 延遲 3–6 小時的週一 cron。
        if ref.weekday() == 6:
            ref += timedelta(days=1)
    midnight = ref.replace(hour=0, minute=0, second=0, microsecond=0)
    period_end = midnight - timedelta(days=midnight.weekday())
    period_start = period_end - timedelta(days=DIGEST_DAYS)
    return period_start, period_end


def _to_utc_str(dt: datetime) -> str:
    """轉成與 SQLite created_at 相同的 UTC 格式 'YYYY-MM-DD HH:MM:SS'"""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def run(dry_run: bool = False, ref_date: str | None = None):
    period_start, period_end = _period_bounds(ref_date)
    since_utc = _to_utc_str(period_start)
    until_utc = _to_utc_str(period_end)

    print(f"\n{'='*55}")
    print(f"📊 Pipeline Digest 開始 — {datetime.now(TPE).strftime('%Y-%m-%d %H:%M')}（台灣）")
    print(f"   窗口（台灣）：{period_start.strftime('%Y-%m-%d %H:%M')} ~ {period_end.strftime('%Y-%m-%d %H:%M')}")
    print(f"   窗口（UTC） ：{since_utc} ~ {until_utc}（半開區間）")
    print(f"{'='*55}")

    articles = get_recent_articles(since_utc=since_utc, until_utc=until_utc)
    print(f"\n📦 本期收集：{len(articles)} 篇（已排除 is_junk=1，未傳 min_score）")

    today = period_end.strftime("%Y-%m-%d")
    since = period_start.strftime("%Y-%m-%d")
    end   = (period_end - timedelta(days=1)).strftime("%Y-%m-%d")

    full_count = sum(1 for a in articles if a.get("content_completeness") == "full")
    coverage   = (full_count / len(articles) * 100) if articles else 0.0

    high, mid, low, stale = _tier_split(articles, since)

    src_counts = defaultdict(int)
    for a in articles:
        src_counts[a.get("source_type") or "unknown"] += 1
    ordered_src_counts = {src: src_counts[src] for src in SOURCE_ORDER if src in src_counts}
    for src, n in src_counts.items():
        if src not in SOURCE_ORDER:
            ordered_src_counts[src] = n

    stats = {
        "date":  today,
        "start": since,
        "end":   end,
        "total": len(articles),
        "full_text_coverage_pct": coverage,
        "high_count": len(high),
        "mid_count": len(mid),
        "low_count": len(low),
        "stale_count": len(stale),
        "src_counts": ordered_src_counts,
        "source_health": get_source_health(since_utc, until_utc),
        "period_end_utc": until_utc,
    }

    md = render_evidence_pack(articles, stats)

    md_path = f"digests/{today}.md"
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)

    if dry_run:
        preview_lines = md.splitlines()
        print("\n" + "\n".join(preview_lines[:80]))
        print(f"\n... (共 {len(preview_lines)} 行，{len(md)} 字元)")
        print(f"\n📝 evidence pack 已寫入 {md_path}（dry-run，跳過寄信與 save_weekly_digest）")
    else:
        print(f"\n📝 evidence pack 已寫入 {md_path}")
        _write_latest_json(today, since, end, md_path)
        send_email(md_path, stats)

    print(f"\n🎉 Pipeline Digest 完成！")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只產生 markdown 預覽，不寄信、不寫 DB")
    parser.add_argument("--date", metavar="YYYY-MM-DD",
                        help="參考日期（台灣），往回對齊到該週週一作為期末；預設為台灣今天")
    parser.add_argument("--print-period-end", action="store_true",
                        help="只印出本期期末日期（即週報檔名 digests/<日期>.md），不產生週報；供 digest.yml 判斷是否已產生")
    args = parser.parse_args()
    if args.print_period_end:
        print(_period_bounds(args.date)[1].strftime("%Y-%m-%d"))
    else:
        run(dry_run=args.dry_run, ref_date=args.date)
