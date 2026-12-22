"""Decides, in code, which questions the model may answer at all.

The model never sees questions in the "leave for you" categories, so a prompt
mistake (or a hostile form) can't make it answer them."""

import re


def _rx(p):
    return re.compile(p, re.IGNORECASE)


# Never filled, even if asked nicely.
BLOCKED = _rx(r"\bssn\b|social security|national id|date of birth|\bdob\b|birth ?date|birthday|passport|"
              r"driver.?s? licen|bank account|routing number|credit card|\bpassword\b|mother.?s maiden")
# Marketing / talent-pool opt-ins: optional, left unticked.
OPT_IN = _rx(r"text messages?|\bsms\b|whatsapp|marketing|newsletter|talent (community|pool|network)|"
             r"(contact|notify|email) me (about|when|with)|future (job |career )?(opportunit|opening|role|position)")
# Legal statements made in your name.
ATTEST = _rx(r"\bi (hereby )?(certify|attest|acknowledge|agree|consent|confirm|declare|understand|have read)|"
             r"do you (agree|consent|acknowledge)|privacy (policy|notice|statement)|terms (of|and)|"
             r"\bsignature\b|arbitration|attestation|by (checking|selecting|clicking|submitting)|personal data|"
             r"true (and|,) (correct|complete|accurate)|data (processing|protection|retention)|\bgdpr\b|candidate notice")
# Facts only you know, with consequences if wrong. Answered only from memory.
PERSONAL = _rx(r"criminal|convict|felony|misdemeanor|non-?compete|restrictive covenant|contractual restriction|"
               r"clearance|export control|\bitar\b|\bear99?\b|u\.?s\.? person|related to (any|an|a)\b|relative|family member|"
               r"conflict of interest|government (official|employee)|debarred|"
               r"salary|compensation (expect|require)|desired (pay|compensation)|pay (rate|expectation|range)|hourly rate|rate of pay|"
               r"terminated|dismissed|disciplinary|other offers?|competing offer|offer deadline")
ELIGIBILITY = _rx(r"authori[sz]ed to work|work authori[sz]ation|legally (authori|eligible|permitted|able|entitled)|right to work|"
                  r"eligible to work|sponsor|visa\b|work permit|\bcpt\b|\bopt\b|citizen|immigration|foreign national")
DEMOGRAPHIC = [
    ("transgender", _rx(r"transgender")),
    ("orientation", _rx(r"sexual orientation|lgbt|queer")),
    ("pronouns", _rx(r"pronoun")),
    ("hispanic", _rx(r"hispanic|latin[oax]")),
    ("race", _rx(r"\brac(e|ial)\b|ethnic")),
    ("gender", _rx(r"\bgender\b|\bsex\b")),
    ("veteran", _rx(r"veteran|military|armed forces|uniformed service")),
    ("disability", _rx(r"disabilit|disabled|chronic condition|accommodation")),
    ("age", _rx(r"\bage (range|group|bracket)|how old|your age|first.generation|socioeconomic|religio")),
]
NO_AI = _rx(r"(do not|don.?t|please (avoid|refrain)|without|not (permitted|allowed)|prohibit\w*|ask that you not|refrain from)"
            r"[^.?!]{0,90}\b(ai|a\.i\.|artificial intelligence|chat ?gpt|claude|llms?|language models?|generative)\b|"
            r"\b(ai|chat ?gpt|llm|generative)[- ](generated|written|assisted)\b[^.?!]{0,60}(not|disqualif|reject|prohibit)|"
            r"\bai policy\b")
ESSAY = _rx(r"^why\b|\bwhy (do|are|would|did|this|us|we|you)|describe|tell us|explain|what (excites|interests|motivates|draws)|"
            r"in (a few|your own|\d+)|share (a|an|your|something)|walk us|most proud|example of|how would you|elaborate|cover letter")
RESUME = _rx(r"resume|résumé|\bcv\b|curriculum")
COVER = _rx(r"cover.?letter")

STANDARD = [
    ("location", _rx(r"^(your |current |candidate )?(location|city)( ?\((city|city, state)\))?$|current (location|city)|"
                     r"where (are you|do you) (currently )?(located|based|live|reside|living)")),
    ("preferred_name", _rx(r"preferred (first )?name|nickname|name you go by|goes? by")),
    ("first_name", _rx(r"^(legal )?(first|given) name|first_name|legalname--firstname")),
    ("last_name", _rx(r"^(legal )?(last|family) name|surname|last_name|legalname--lastname")),
    ("full_name", _rx(r"^(your |legal |full |legal full )?name$|full (legal )?name|_systemfield_name")),
    ("email", _rx(r"^(confirm |your |school |personal )?e-?mail( address)?$|_systemfield_email")),
    ("phone", _rx(r"^(your |mobile |cell |primary )?(phone|mobile|telephone)( number)?$")),
    ("linkedin", _rx(r"linked ?in")),
    ("github", _rx(r"git ?hub")),
    ("website", _rx(r"^(personal |other )?(website|portfolio)( url| link)?$|portfolio (url|link|website)|personal (site|website)")),
]


def classify(field: dict) -> tuple[str, str | None]:
    """-> (category, profile key). Categories: blocked, opt_in, attest,
    personal, eligibility, demographic, file, standard, essay, general."""
    label = field["label"]
    text = f"{label} {field.get('help', '')}"
    if field["kind"] == "file":
        if COVER.search(label) or COVER.search(field.get("name", "")):
            return "cover_letter", None
        return ("resume", None) if RESUME.search(f"{label} {field.get('name', '')}") else ("file", None)
    if BLOCKED.search(label):
        return "blocked", None
    if field["kind"] == "checkbox" and DECLINE.search(label):
        return "opt_in", None  # "I decline to answer these": your call
    for key, rx in DEMOGRAPHIC:
        # A long consent paragraph that mentions "race" is still a consent.
        if rx.search(label) and not (len(label) > 160 and ATTEST.search(label)):
            return "demographic", key
    if PERSONAL.search(label):
        return "personal", None
    if ELIGIBILITY.search(label):
        return "eligibility", None
    if OPT_IN.search(label):  # before ATTEST: "I agree to receive text messages"
        return "opt_in", None
    if ATTEST.search(label):
        return "attest", None
    if field["kind"] in ("text", "combobox"):
        for key, rx in STANDARD:
            if len(label) < 80 and (rx.search(label) or rx.search(field.get("name", ""))):
                return "standard", key
    if COVER.search(label):
        return "cover_letter", None
    if field["kind"] == "textarea" or (field["kind"] == "text" and (ESSAY.search(label) or len(label) > 110)):
        return "essay", None
    if NO_AI.search(text):
        return "attest", None
    return "general", None


# An answer option that asserts an immigration status, not just yes/no.
STATUS_CLAIM = _rx(r"\bvisa|citizen|permanent resident|green card|\bnational\b|asylee|refugee|\b(h-?1b|f-?1|j-?1|opt|cpt|tn|ead)\b")
DECLINE = _rx(r"decline|prefer not|rather not|(do not|don.?t) (wish|want)|not to (say|answer|disclose|specify|self)|choose not")
AGREE = _rx(r"^(yes|i (hereby )?(agree|accept|acknowledge|certify|consent|confirm|understand|have read)|agree|accept|acknowledged?|confirm(ed)?|i do)\b")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+#%.]+", " ", s.lower()).strip()


STATES = dict(zip(
    "al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy dc".split(),
    "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|district of columbia".split("|")))


def _tokens(s: str) -> set[str]:
    out = set()
    for t in _norm(s).split():
        out.update(STATES.get(t, t).split())
    return out - {"the", "of", "a", "an", "and", "at", "in", "or"}


def match_option(value: str, options: list[str], strict: bool = True) -> str | None:
    """The one option that means `value`, or None if unclear. strict=False
    (typeahead results) accepts the first good match among near-duplicates."""
    if not value or not options:
        return None
    v = _norm(value)
    normed = [(_norm(o), o) for o in options]
    for n, o in normed:
        if n == v:
            return o
    if DECLINE.search(value):
        hits = [o for o in options if DECLINE.search(o)]
        return hits[0] if hits else None
    if v in ("yes", "no"):
        hits = [o for n, o in normed if n.split()[:1] == [v]]
        return hits[0] if len(hits) == 1 else None
    for test in (lambda n: n.startswith(v + " ") or v.startswith(n + " "),
                 lambda n: len(v) > 3 and len(n) > 3 and (f" {v} " in f" {n} " or f" {n} " in f" {v} ")):
        hits = [o for n, o in normed if n and test(n)]
        if len(hits) == 1 or (hits and not strict):
            return hits[0]
    vt = _tokens(value)
    scored = sorted(((len(vt & _tokens(o)) / max(1, len(vt | _tokens(o))), -i, o) for i, o in enumerate(options)), reverse=True)
    best, runner = scored[0], scored[1] if len(scored) > 1 else (0, 0, "")
    if best[0] >= (0.6 if strict else 0.4) and (not strict or best[0] > runner[0]):
        return best[2]
    return None
