# ============================================================
# config.py — 所有設定集中在這裡
#
# 使用方式：
# 1. 填入 WATCHLIST（公司代碼 + SEC CIK）
# 2. 填入 Email 設定
# 3. GitHub Actions 會從 Secrets 自動注入 API Keys
#
# SEC CIK 查詢：https://www.sec.gov/cgi-bin/browse-edgar
# 搜尋公司名稱 → 找到後複製 CIK 號碼填入
# ============================================================

import os

# ── Evidence Pack 設定（規則式評分）─────────────────────────────
EVIDENCE_FULL_TEXT_THRESHOLD = 7    # >= 此分數內嵌 full_content
EVIDENCE_SUMMARY_THRESHOLD   = 4    # >= 此分數內嵌 RSS summary
EVIDENCE_FULL_TEXT_CHARS     = 1000 # full_content 內嵌字數上限

# 高訊號層名額與「只有導言」的分數上限（2026-12-10，維修清單 SC-1）
# 補關鍵字後高訊號層從 25 則膨脹到 62 則，其中 40 則是只有導言的 DIGITIMES，高層分不出輕重。
EVIDENCE_HIGH_MAX            = 20   # 高訊號層最多幾則，超過的依序降到中訊號層
EVIDENCE_HIGH_MAX_NON_FULL   = 6    # 其中「沒有全文」（只有導言／只有標題）的最多幾則（約 1/3）
EVIDENCE_PARTIAL_SCORE_CAP   = 6    # content_completeness 不是 full（只有導言／只有標題）的條目，週報分數上限
                                    # ——但命中 WATCH_COMPANIES 的不受此上限（持股新聞寧可多留）
# 同分時的來源優先順序（一手來源在前）；沒列到的排最後
EVIDENCE_SOURCE_PRIORITY = [
    "sec_edgar", "trendforce", "semianalysis", "next_platform", "semi_engineering",
    "eetimes", "fabricated_knowledge", "digitimes", "serve_the_home", "toms_hardware",
]

# 收錄窗口外的舊文（維修清單 SS-10）：網址日期或 RSS 發布日（取較早者）早於本期起點超過
# 這個天數，就移到週報的「舊聞」區（DIGITIMES 的 RSS 日期常比網址日期晚 1–4 天）
EVIDENCE_STALE_GRACE_DAYS    = 2

# 持股／關注公司（rule_scorer：標題命中任一 +WATCH_COMPANY_BONUS；維修清單 SC-2）
# 原本「nvidia」只算一般關鍵字 +1，Samsung、Intel、AMD、Broadcom、KLA、AWS 都不在表上，
# 第一大持股的董事會／聽證新聞大多落在 4–6 分。增減持股時改這裡。
# 每項是正規表示式，不分大小寫；"(?-i:...)" 內要大小寫完全相同（KLA、AMD、AWS 這種短字）
WATCH_COMPANIES = {
    "NVDA": [r"\bnvidia\b", r"\bjensen huang\b", r"\bhuang\b", r"\bblackwell\b", r"\bgb[23]00\b", r"\bvera rubin\b"],
    "MU":   [r"\bmicron\b"],
    "TSM":  [r"\btsmc\b", r"taiwan semiconductor"],
    "SKHY": [r"\bsk ?hynix\b", r"\bhynix\b"],
    "KLAC": [r"(?-i:\bKLA\b)", r"kla corp"],
    "AVGO": [r"\bbroadcom\b"],
    "GOOG": [r"\bgoogle\b", r"\balphabet\b"],
    "Samsung": [r"\bsamsung\b"],
    "Intel":   [r"\bintel\b"],
    "AMD":     [r"(?-i:\bAMD\b)"],
    "AWS":     [r"(?-i:\bAWS\b)", r"amazon web services"],
}
WATCH_COMPANY_BONUS = 2
# 公司治理／法律類詞（命中任一 +GOVERNANCE_BONUS）
GOVERNANCE_KEYWORDS = [
    r"\binvestigat(?:e|es|ed|ion|ions)\b", r"\bprobes?\b", r"\bsubpoena", r"\bresign(?:s|ed|ation)?\b",
    r"material weakness", r"\bsmuggl(?:e|ed|ing|er|ers)\b", r"\bindict", r"\blawsuits?\b",
    r"\btestimony\b", r"\bhearings?\b", r"\baccused\b", r"\bspy\b", r"(?-i:\bSEC\b)", r"\bwillful blindness\b",
]
GOVERNANCE_BONUS = 1

# ── Email 設定 ────────────────────────────────────────────────
EMAIL_SENDER    = os.environ.get("EMAIL_SENDER", "")
EMAIL_PASSWORD  = os.environ.get("EMAIL_PASSWORD", "")       # Gmail App Password
EMAIL_RECEIVERS = os.environ.get("EMAIL_RECEIVERS", "")      # 逗號分隔，例如 "a@gmail.com,b@gmail.com"
SMTP_HOST       = "smtp.gmail.com"
SMTP_PORT       = 587

# ── 資料庫 ────────────────────────────────────────────────────
DB_PATH = "data/industry_radar.db"

# ── 台股月營收追蹤名單 ────────────────────────────────────────
# 來源：FinMind API（免費，不需 Token）
# 格式：股票代號 → 公司名稱
TW_WATCHLIST = {
    "2330": "台積電",
    "3711": "日月光投控",
    "2408": "南亞科",
    "3037": "欣興",
}

# ── 追蹤公司名單 ──────────────────────────────────────────────
# 新增公司步驟：
# 1. 去 https://www.sec.gov/cgi-bin/browse-edgar 搜尋公司名
# 2. 複製 CIK（純數字，前面補零到 10 位）
# 3. 貼到下方
#
# 注意：非美股（如 SK Hynix）沒有 SEC CIK，留空字串即可
# 系統仍會從其他源頭（TrendForce、SemiAnalysis）抓取相關報導
WATCHLIST = {
    # ── AI 晶片 ──────────────────────────────────────────────
    "NVDA": {"name": "NVIDIA",           "sec_cik": "0001045810"},
    "AMD":  {"name": "AMD",              "sec_cik": "0000002488"},
    "INTC": {"name": "Intel",            "sec_cik": "0000050863"},
    "AVGO": {"name": "Broadcom",         "sec_cik": "0001649338"},
    "QCOM": {"name": "Qualcomm",         "sec_cik": "0000804328"},
    "MRVL": {"name": "Marvell Technology","sec_cik": "0001058057"},

    # ── 記憶體 ───────────────────────────────────────────────
    "MU":   {"name": "Micron",           "sec_cik": "0000723125"},

    # ── 晶圓代工 / 封裝 ──────────────────────────────────────
    "TSM":  {"name": "TSMC",             "sec_cik": "0001046179"},
    "ASX":  {"name": "ASE Technology",   "sec_cik": "0001060349"},

    # ── 需求端（Hyperscaler / AI CapEx 驅動）────────────────
    "MSFT": {"name": "Microsoft",        "sec_cik": "0000789019"},
    "GOOGL":{"name": "Alphabet",         "sec_cik": "0001652044"},
    "AMZN": {"name": "Amazon",           "sec_cik": "0001018724"},
    "META": {"name": "Meta Platforms",   "sec_cik": "0001326801"},

    # ── 設備端（半導體設備 / CapEx leading indicator）────────
    "ASML": {"name": "ASML Holding",     "sec_cik": "0000937966"},
    "AMAT": {"name": "Applied Materials","sec_cik": "0000006951"},
    "LRCX": {"name": "Lam Research",     "sec_cik": "0000707549"},
    "KLAC": {"name": "KLA",              "sec_cik": "0000319201"},   # 2026-12-10 加入（持股）

    # ── 亞洲廠商（無 SEC，靠 TrendForce / SemiAnalysis 追蹤）─
    "000660.KS": {"name": "SK Hynix",    "sec_cik": ""},
    "005930.KS": {"name": "Samsung",     "sec_cik": ""},
}

# ── 資料來源設定 ──────────────────────────────────────────────

# SemiAnalysis — Substack 公開 RSS
# 只有免費文章，付費文章需手動餵入（見 README）
SEMIANALYSIS_RSS = "https://newsletter.semianalysis.com/feed"

# ── 半導體 / 技術媒體 RSS（新增）─────────────────────────────
# 需要關鍵字過濾（混合內容站）
SEMI_ENGINEERING_RSS   = "https://semiengineering.com/feed/"
EETIMES_RSS            = "https://www.eetimes.com/feed/"
TOMS_HARDWARE_RSS      = "https://www.tomshardware.com/feeds/all"

# 聚焦站，不需過濾
SERVE_THE_HOME_RSS     = "https://www.servethehome.com/feed/"
NEXT_PLATFORM_RSS      = "https://www.nextplatform.com/feed/"
FABRICATED_KNOWLEDGE_RSS = "https://www.fabricatedknowledge.com/feed"

# TrendForce — 公開新聞頁面（爬蟲，抓第 1、2 頁，不做關鍵字過濾，交由 rule_score 分層）
TRENDFORCE_NEWS_URL = "https://www.trendforce.com/news/"

# 標題去重豁免：固定格式的系列文（每期數據不同，但標題相似度常 > 0.6 被誤擋）
# 以 re.match 比對標題開頭；真正的重複仍由 DB 的 URL 唯一性擋住
TITLE_SIMILARITY_EXEMPT_PATTERNS = [
    r"^\[Insights\] Memory Spot Price Update:",
]

# DIGITIMES — RSS
DIGITIMES_RSS = "https://www.digitimes.com/rss/daily.xml"

# SEC EDGAR — 官方 API（免費，無需 API Key）
# 追蹤的表單類型：
#   8-K  → 重大事件公告（法說會、重大合約）
#   10-Q → 季報（財務數據、CapEx）
#   10-K → 年報
SEC_FILING_TYPES = ["8-K", "10-Q"]

# 8-K 高價值 Item 白名單：只有包含以下 Item 的 8-K 才會被收錄
# 2.02 — Results of Operations（法說會 / 財報）
# 7.01 — Regulation FD Disclosure（earnings press release）
# 1.01 — Entry into Material Agreement（重大合約）
SEC_8K_VALUABLE_ITEMS = ["2.02", "7.01", "1.01"]
SEC_USER_AGENT   = os.environ.get("SEC_USER_AGENT", "IndustryRadar jason071491@gmail.com")
# SEC EDGAR 要求 User-Agent 格式：「公司名稱 email」
# 請把 GitHub Secret SEC_USER_AGENT 設為你的 email，例如：
# "IndustryRadar your@email.com"

# ── 週報設定 ──────────────────────────────────────────────────
# 每個 RSS 來源每次最多收幾篇（關鍵字過濾後才套用上限）
# 原本是 10（當年為了避免 Email 過長，現在週報是附件，這個理由已不存在）。
# 2026-11 的 collect_runs 顯示 DIGITIMES 每天過濾後有 27–69 篇、Tom's 13–38 篇，
# 上限 10 讓大部分文章永遠漏收（每天只跑一次、只拿當下最新的 10 篇）。
# 提高到 50；重複文章由網址去重與標題去重擋掉。
# 2026-12-10：DIGITIMES 在 12/1、12/4、12/9 過濾後有 53–55 篇，仍被截到 50
# （GitHub 排程晚跑時，兩次收集之間累積的文章更多），再提高到 100。
MAX_ARTICLES_PER_SOURCE = 100

# 撈幾天內的文章生成週報
DIGEST_DAYS = 7

# ── 各源頭顯示設定 ────────────────────────────────────────────
SOURCE_META = {
    "semianalysis":        {"label": "SemiAnalysis",           "icon": "🔬", "color": "#6366f1"},
    "trendforce":          {"label": "TrendForce",              "icon": "📊", "color": "#0ea5e9"},
    "digitimes":           {"label": "DIGITIMES",               "icon": "📡", "color": "#10b981"},
    "sec_edgar":           {"label": "SEC EDGAR 法說會/季報",   "icon": "📋", "color": "#f59e0b"},
    "tw_revenue":          {"label": "台股月營收",               "icon": "🇹🇼", "color": "#e11d48"},
    "semi_engineering":    {"label": "Semiconductor Engineering","icon": "⚙️", "color": "#7c3aed"},
    "eetimes":             {"label": "EE Times",                "icon": "⚡", "color": "#b45309"},
    "toms_hardware":       {"label": "Tom's Hardware",          "icon": "🖥️", "color": "#0369a1"},
    "serve_the_home":      {"label": "ServeTheHome",            "icon": "🗄️", "color": "#0f766e"},
    "next_platform":       {"label": "Next Platform",           "icon": "🚀", "color": "#7e22ce"},
    "fabricated_knowledge":{"label": "Fabricated Knowledge",    "icon": "🏭", "color": "#be123c"},
}

SOURCE_ORDER = [
    "sec_edgar", "tw_revenue",
    "semianalysis", "fabricated_knowledge",
    "semi_engineering", "next_platform",
    "trendforce", "digitimes",
    "eetimes", "toms_hardware", "serve_the_home",
]