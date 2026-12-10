"""Rule-based scorer.

score_by_rules(title, source_type) -> int (1-10)
is_junk(title, source_type) -> bool
"""

import re

from config import WATCH_COMPANIES, WATCH_COMPANY_BONUS, GOVERNANCE_KEYWORDS, GOVERNANCE_BONUS

SOURCE_BASE = {
    'sec_edgar': 7,
    'semianalysis': 7,
    'trendforce': 6,
    'digitimes': 5,
    'next_platform': 5,
    'semi_engineering': 4,
    'eetimes': 4,
    'fabricated_knowledge': 4,
    'toms_hardware': 3,
    'serve_the_home': 3,
    'seeking_alpha': 4,
}
DEFAULT_SOURCE_BASE = 4

POSITIVE_KEYWORDS = [
    'hbm', 'dram', 'nand', 'cowos', 'packaging', 'hybrid bonding', 'wafer',
    'capex', 'fab', 'capacity', 'expansion', 'mass production', 'yield', 'yields',
    'shortage', 'shortages', 'supply chain', 'price hike', 'foundry',
    '2nm', '3nm', '1.4nm', '18a', 'node',
    # tsmc／sk hynix／hynix／micron 移到 config.WATCH_COMPANIES（+2，只算一次）；
    # 原本 'sk hynix' 與 'hynix' 會同時命中，等於重複加分
    'kioxia', 'ymtc', 'smic', 'asml',
    'applied materials', 'lam research', 'rapidus', 'tokyo electron',
    '10-q', '8-k', 'earnings', 'guidance',
]

# 2026-11-30 新增：價格／供需／景氣循環／政策／公司治理類詞。
# 原本的 POSITIVE_KEYWORDS 偏製程技術詞，導致「記憶體過剩警告」「現貨價」
# 「TrendForce 預測 2027 停漲」這類市場訊號長期落在中低層。
# 這組用「整個單字」比對（\b...\b），避免 'ban' 命中 'bank'、'ceo' 命中別的字。
# 命中數與 POSITIVE_KEYWORDS 合併計算，一樣受 POS_CAP 上限限制。
POSITIVE_WORD_KEYWORDS = [
    'memory', 'glut', 'oversupply', 'undersupply', 'inventory',
    'price', 'prices', 'pricing', 'contract price', 'contract prices',
    'spot price', 'spot prices', 'stabilize', 'stabilise', 'downturn', 'boom',
    'export control', 'export controls', 'sanction', 'sanctions',
    'tariff', 'tariffs', 'ceo', 'trendforce',
    # 'nvidia' 移到 config.WATCH_COMPANIES（+2）
]
_POSITIVE_WORD_RES = [re.compile(r'\b' + re.escape(kw) + r'\b') for kw in POSITIVE_WORD_KEYWORDS]

NEGATIVE_KEYWORDS = [
    'review', 'benchmark', 'hands-on', 'roundup', 'tested', 'best',
    'rtx', 'ryzen', 'radeon', 'geforce', 'motherboard', 'laptop', 'mini pc',
    'keyboard', 'monitor', 'gaming', 'steam', 'console',
    'deal', 'deals', 'save', 'discount', 'msrp', 'sale', 'prime day', 'off', 'now just',
]

# 持股／關注公司與治理類詞：在 POS_CAP 之外另外加分（2026-12-10，維修清單 SC-2）。
# 比對原始標題、不分大小寫；樣式內寫 (?-i:...) 的部分要大小寫完全相同。
_WATCH_COMPANY_RES = {
    name: [re.compile(p, re.IGNORECASE) for p in patterns]
    for name, patterns in WATCH_COMPANIES.items()
}
_GOVERNANCE_RES = [re.compile(p, re.IGNORECASE) for p in GOVERNANCE_KEYWORDS]


def watch_company_hits(title: str) -> list[str]:
    """標題命中哪些持股／關注公司（config.WATCH_COMPANIES 的鍵）"""
    title = title or ''
    return [name for name, rxs in _WATCH_COMPANY_RES.items() if any(rx.search(title) for rx in rxs)]


def governance_hit(title: str) -> bool:
    title = title or ''
    return any(rx.search(title) for rx in _GOVERNANCE_RES)


POS_CAP = 4
NEG_CAP = 4
HARD_CAP_SCORE = 3


def _hard_cap_hit(title: str) -> bool:
    lower = title.lower()

    if '$' in title and any(w in lower for w in ('save', 'off', 'deal', 'discount')):
        return True
    if title.startswith('Save '):
        return True
    if ' review' in lower:
        return True
    if 'prime day' in lower:
        return True
    return False


def score_by_rules(title: str, source_type: str) -> int:
    if title is None:
        title = ''
    lower = title.lower()

    base = SOURCE_BASE.get(source_type, DEFAULT_SOURCE_BASE)

    pos_hits = sum(1 for kw in POSITIVE_KEYWORDS if kw in lower)
    pos_hits += sum(1 for rx in _POSITIVE_WORD_RES if rx.search(lower))
    neg_hits = sum(1 for kw in NEGATIVE_KEYWORDS if kw in lower)

    pos_score = min(pos_hits, POS_CAP)
    neg_score = min(neg_hits, NEG_CAP)

    score = base + pos_score - neg_score
    if watch_company_hits(title):
        score += WATCH_COMPANY_BONUS
    if governance_hit(title):
        score += GOVERNANCE_BONUS

    if _hard_cap_hit(title):
        score = min(score, HARD_CAP_SCORE)

    score = max(1, min(10, score))
    return int(score)


# ---------------------------------------------------------------------------
# is_junk: exclusion-only classifier. Does not score; only flags obvious
# noise (consumer-product deals/reviews) so it can be filtered out before
# scoring. sec_edgar and tw_revenue are exempt (formatted, non-prose titles).
# ---------------------------------------------------------------------------

JUNK_EXEMPT_SOURCES = {'sec_edgar', 'tw_revenue'}

# phrase-level (not substring) triggers for "off" / "save" to avoid
# matching 'offer', 'office', 'official', 'offload', etc.
RULE_A_OFF_SAVE_PHRASES = [
    ' off ', '% off', 'off this', 'off the', 'save $',
]
RULE_A_DEAL_WORDS = ['deal', 'deals', 'discount']

# a $ + deal/off/save phrase is not junk if it's actually business/M&A news
RULE_A_BUSINESS_EXCLUSIONS = [
    'billion', 'million', 'trillion', ' bn', 'acquisition', 'merger', 'partnership',
]

RULE_C_EXCLUSIONS = ['under review', 'in review', 'reviewing']

RULE_E_PHRASES = [
    'hands-on', 'best of', 'buying guide', 'msrp', 'now just', 'all-time low', 'giveaway',
]

CONSUMER_WORDS = [
    'rtx', 'ryzen', 'radeon', 'geforce', 'motherboard', 'laptop',
    'mini pc', 'keyboard', 'monitor', 'gaming', 'console', 'prebuilt',
]

TRANSACTION_WORDS = [
    'price', 'deal', 'sale', 'cheap', 'budget', 'bundle', 'combo',
]


def _rule_a(title: str, lower: str) -> bool:
    if not ('$' in title and (
        any(p in lower for p in RULE_A_OFF_SAVE_PHRASES)
        or any(w in lower for w in RULE_A_DEAL_WORDS)
    )):
        return False
    if any(w in lower for w in RULE_A_BUSINESS_EXCLUSIONS):
        return False
    return True


def _rule_c(title: str, lower: str) -> bool:
    if any(p in lower for p in RULE_C_EXCLUSIONS):
        return False
    return ' review' in lower


def _rule_d(title: str, lower: str) -> bool:
    return 'prime day' in lower


def _rule_e(title: str, lower: str) -> bool:
    return any(p in lower for p in RULE_E_PHRASES)


def _rule_f(title: str, lower: str) -> bool:
    has_consumer = any(w in lower for w in CONSUMER_WORDS)
    has_transaction = any(w in lower for w in TRANSACTION_WORDS)
    return has_consumer and has_transaction


JUNK_RULES = {
    'A': _rule_a,
    'C': _rule_c,
    'D': _rule_d,
    'E': _rule_e,
    'F': _rule_f,
}


def junk_rule_hits(title: str, source_type: str) -> dict:
    """Return {rule_letter: bool} for each exclusion rule.

    All False when source_type is exempt, regardless of title content.
    """
    if title is None:
        title = ''
    if source_type in JUNK_EXEMPT_SOURCES:
        return {k: False for k in JUNK_RULES}
    lower = title.lower()
    return {k: fn(title, lower) for k, fn in JUNK_RULES.items()}


def is_junk(title: str, source_type: str) -> bool:
    if source_type in JUNK_EXEMPT_SOURCES:
        return False
    hits = junk_rule_hits(title, source_type)
    return any(hits.values())
