"""What a posting says it pays, as one short line like "$21–$25 / hour"."""

import html
import re

CUE = re.compile(r"\bpay\b|\bpays\b|\bpaid\b|salar|\bwages?\b|compensation|hourly|\brates?\b|\bearn\b|remuneration|\brange\b", re.I)
# Money that isn't the pay, when it's right next to the amount.
OTHER = re.compile(r"tuition|scholarship|bonus|reimburse|revenue|\bfund|401|insurance|housing|relocation|allowance|minimum wage|award|budget|raised|assets", re.I)
GRAD = re.compile(r"master|\bms\b|\bm\.s|ph\.?d|\bmba\b|post-?grad|(?<!under)(?<!under-)graduate (student|study|degree|level|intern)|doctora", re.I)
SIGN = r"(?:US\$|USD ?\$?|CA\$|C\$|CAD ?\$?|[$£€])"
CODE = r"(?:USD|CAD|CDN|GBP|EUR)\b"
AMOUNT = r"(?P<n#>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?!\d|[.,]\d)\s?(?P<k#>k\b)?(?!\s?(?:%|\+?\s?(?:million|billion|trillion|mm?\b|bn?\b)))"
UNIT = (r"(?:(?:/|\bper\b|\ban?\b|\beach\b|\bp\.)\s*(?:hr|hour|h\b|year|yr|annum|a\.|month|mo\b|week|wk)|\(?\b(?:hourly|annually|annualized|annual|yearly|"
        r"bi-?weekly|monthly|weekly))")
MONEY = re.compile(rf"(?P<s1>{SIGN})?\s?{AMOUNT.replace("#", "1")}\s?(?P<c1>{CODE})?\s*(?P<u1>{UNIT})?"
                   rf"(?:\s*(?:-|–|—|\bto\b|\band\b|\bthrough\b)\s*(?P<s2>{SIGN})?\s?{AMOUNT.replace("#", "2")})?\s?\(?(?P<c2>{CODE})?\s*(?P<u2>{UNIT})?\s*\(?(?P<c3>{CODE})?", re.I)
PERIODS = [("two weeks", r"bi-?weekly"), ("hour", r"hour|\bhr|/ ?h\b"), ("year", r"annual|annum|year|\byr|p\.\s*a"), ("month", r"month|\bmo\b"), ("week", r"(?<!bi)(?<!bi-)week|\bwk")]
LIMITS = {"hour": (7, 250), "year": (15_000, 600_000), "month": (500, 20_000), "two weeks": (400, 10_000), "week": (200, 5_000)}


def _period(words: str) -> str:
    """The period named last, since that's the one nearest the amount."""
    found = [(m.start(), -i, name) for i, (name, rx) in enumerate(PERIODS) for m in re.finditer(rx, words, re.I)]
    return max(found)[2] if found else ""


def _fits(lo: float, hi: float, period: str) -> bool:
    low, high = LIMITS[period]
    return low <= lo <= hi <= high


def _currency(marks: str) -> str:
    marks = marks.upper()
    return "CA$" if re.search(r"CA|CDN|C\$", marks) else "£" if "£" in marks or "GBP" in marks else "€" if "€" in marks or "EUR" in marks else "$"


def line(lo, hi, currency: str = "USD", period: str = "") -> str:
    """The line for known numbers, or "" if they can't be a real wage."""
    try:
        lo, hi = float(lo or hi or 0), float(hi or lo or 0)
    except (TypeError, ValueError):
        return ""
    period = period if period in LIMITS else _period(period) or next((p for p in ("hour", "year") if _fits(lo, hi, p)), "")
    if not period or not _fits(lo, hi, period):
        return ""
    sign = _currency(currency) if re.search(r"USD|CAD|CDN|GBP|EUR|[$£€]", currency.upper()) else currency.upper() + " "
    show = lambda n: sign + (f"{n:,.0f}" if n == int(n) else f"{n:,.2f}")  # noqa: E731
    return (show(lo) if lo == hi else f"{show(lo)}–{show(hi)}") + f" / {period}"


def find(text: str) -> str:
    """The pay a description gives, or "". Several amounts (by city or school
    year) become one range, without the ones only for graduate students."""
    text = " ".join(html.unescape(text or "").replace("\u200b", "").split())
    found = []
    for m in MONEY.finditer(text):
        marks = " ".join(m[g] or "" for g in ("s1", "c1", "s2", "c2", "c3"))
        if not marks.strip():
            continue
        lo = float(m["n1"].replace(",", "")) * (1000 if m["k1"] else 1)
        hi = float(m["n2"].replace(",", "")) * (1000 if m["k2"] else 1) if m["n2"] else lo
        if m["k2"] and not m["k1"] and lo < 1000:
            lo *= 1000  # "$40-50k"
        if lo > hi:
            hi = lo
        before, after = text[max(0, m.start() - 130):m.start()], text[m.end():m.end() + 70]
        unit = _period(m["u2"] or m["u1"] or "")
        if unit != "hour" and (not CUE.search(before + " " + after) or OTHER.search(before[-30:]) or OTHER.search(after[:25])):
            continue
        if re.search("minimum wage", before[-40:] + after[:25], re.I):
            continue
        period = unit
        if not period:
            period = _period(before[-60:])
            if not period or not _fits(lo, hi, period):
                period = next((p for p in ("hour", "year") if _fits(lo, hi, p)), "")
        if period and _fits(lo, hi, period):
            found.append((lo, hi, _currency(marks), period, bool(GRAD.search(before[-35:]) or re.match(r"\W*for ", after) and GRAD.search(after[:22]))))
    found = [f for f in found if not f[4]] or found
    for period in ("hour", "year", "month", "two weeks", "week"):
        same = [f for f in found if f[3] == period]
        same = [f for f in same if f[2] == same[0][2]]
        if same:
            return line(min(f[0] for f in same), max(f[1] for f in same), same[0][2], period)
    return ""
