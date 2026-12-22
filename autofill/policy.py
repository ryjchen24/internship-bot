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
# Joining a company's talent community: answered from Profile, "No" unless you change it.
TALENT = _rx(r"\b(join|joining|sign(ed)? up|subscribe|become|enrol\w*|opt(ing)? ?-?in|(be|being) (added|included|part)|add me|include me|member)\b.{0,80}"
             r"\btalent (community|communities|pool|network|pipeline|bank)|^\W*(\S+ ){0,4}talent (community|pool|network|pipeline|bank)\W*$")
# Worded so that "No" would sign you up.
REVERSED = _rx(r"\b(like|want|wish|prefer|choose|request|elect) (to )?(opt.?out|not|unsubscribe|be removed)|^\W*(opt.?out|do not|don.?t|unsubscribe)|\b(not|never) (want|wish|like) to")
REFUSE = _rx(r"^\W*(no\b|not (interested|now|at this time)|i (do not|don.?t|decline|would not|am not)|do not|don.?t|decline|opt.?out)")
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
               r"terminated|dismissed|disciplinary|other offers?|competing offer|offer deadline|outstanding offers?|"
               r"public official|politically exposed|background (check|screen|investigation)|drug (test|screen)|"
               r"pleaded|been arrested|contractual (obligation|agreement)|non-?solicit|fired from|asked to resign|"
               r"cuba\b.*iran|contact (your|any) (current|present|previous) employer|notice period")
# Which profile answer settles each of those. First match wins.
PERSONAL_KEYS = [
    ("criminal", _rx(r"convict|felony|misdemeanor|pleaded|been arrested|criminal (history|record|offen|charge)")),
    ("background_check", _rx(r"background (check|screen|investigation)")),
    ("drug_test", _rx(r"drug (test|screen)")),
    ("restricted_country", _rx(r"cuba\b.*iran")),
    ("us_person", _rx(r"export control|\bitar\b|\bear99?\b|u\.?s\.? person")),
    ("clearance_eligible", _rx(r"(obtain|eligible|able|get|willing|qualify)\b.*clearance")),
    ("clearance", _rx(r"clearance")),
    ("noncompete", _rx(r"non-?compete|non-?solicit|restrictive covenant|contractual (restriction|obligation|agreement)")),
    ("government", _rx(r"government (official|employee)|public official|politically exposed")),
    ("relatives", _rx(r"related to (any|an|a)\b|relative|family member")),
    ("conflict", _rx(r"conflict of interest")),
    ("contact_employer", _rx(r"contact (your|any) (current|present|previous) employer")),
    ("notice", _rx(r"notice period")),
    ("offers", _rx(r"other offers?|competing offer|offer deadline|outstanding offers?")),
    ("pay", _rx(r"salary|compensation|\bpay\b|hourly rate|rate of pay")),
    ("terminated", _rx(r"terminated|dismissed|disciplinary|fired from|asked to resign")),
]
EDUCATION = _rx(r"highest\b.{0,40}\b(education|degree|qualification)|\b(level|degree) of education|\beducation(al)? (level|attainment)")
# About that degree, not its level: "What was the major of your highest degree?"
NOT_LEVEL = _rx(r"^\W*if\b|\b(major|field|institution|university|gpa|grade|date|year|when|where|discipline|subject|name)\b|(?<!high )\bschool\b")
# Asks about a degree you already have, not the one you're working on.
FINISHED = _rx(r"complet|attained|earned|obtained|achieved|received|finished|conferred|awarded|\bhold\b")
UNDERWAY = _rx(r"pursuing|in progress|working (on|toward)|enrolled|current(ly)? (stud|attend)|expect")
ESSENTIAL = _rx(r"\bable to perform\b.{0,60}\b(functions?|duties|job)\b|perform the essential (functions|duties)")
SOURCE = _rx(r"^(?!if\b).*how (did|have) you (first |originally |initially )?(hear|learn|find|discover|come across|become aware)|"
             r"^(?!if\b).*where did you (first )?(hear|learn|find|see)|^hear about (us|this)|^((application|recruiting|recruitment|referral|candidate) )?source$")
# The company's own site first, then a job board. Never a school, event or person.
OWN_SITE = _rx(r"career'?s? ?-?(web)?(site|page|portal)|career'?s? (web ?site|web ?page)|careers$|(company|corporate|employer|our|official)\b.{0,25}(web ?site|web ?page|site|page|careers?)|"
               r"jobs? (page|web ?site)|^(the )?(web ?site|careers?)$|\.com$|\bweb ?site$")
JOB_BOARD = _rx(r"job ?-?(board|site|posting|search)|online (posting|ad)|^(internet|online)( search)?$")
NOT_SOURCE = _rx(r"universit|college|campus|school|fair|event|referr|friend|family|agency|internal|employee|current|social|"
                 r"linkedin|indeed|glassdoor|handshake|built ?in|monster|ziprecruiter|dice|google|facebook|instagram|twitter")
# "I certify..." in a form's own words, whatever topics it goes on to mention.
STATEMENT = _rx(r"^\W*(acknowledge?ment|agreement|certification|attestation)\b|^\W*(i (hereby |also |have )?(certify|attest|acknowledge|agree|consent|confirm|declare|understand|read)|"
                r"by (checking|selecting|clicking|submitting|signing|typing))")
# Ticking this one could be untrue, since the answers may be drafted by Claude.
NOT_AI = _rx(r"\b(not|without|never|no)\b[^.?!]{0,90}\b(ai|a\.i\.|artificial intelligence|chat ?gpt|claude|llms?|generative)\b|"
             r"\b(ai|artificial intelligence|chat ?gpt|generative|llms?)\b[^.?!]{0,120}\b(not (be )?(permitted|allowed|used)|prohibit|disqualif)|"
             r"\bmy own (original )?(work|words)\b")
SIGNATURE = _rx(r"\bsignature\b|sign(ed)? (here|by)|typ(e|ing) (your|my) (full |legal )*name")
TODAY = _rx(r"^(today.?s |current |signature )?date( signed| of signature)?( \u2014 (month|day|year))?$")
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
    source, today, education, personal, eligibility, demographic, file, standard,
    essay, general."""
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
    if SOURCE.search(label):
        return "source", None
    if field["kind"] == "text" and TODAY.search(label):
        return "today", None
    if TALENT.search(label):  # before STATEMENT: "By selecting yes, you confirm that you want to join..."
        return "opt_in", "talent_community"
    if len(label) <= 200 and EDUCATION.search(label) and not NOT_LEVEL.search(label):
        return "education", "education_done" if FINISHED.search(label) and not UNDERWAY.search(label) else "education_level"
    if STATEMENT.search(label) and len(label) > 160 and not STATUS_CLAIM.search(label):
        return "attest", None  # it may mention convictions, pay or race, but it's still a statement
    if ESSENTIAL.search(label):  # often adds "with or without accommodation"
        return "personal", "essential_functions"
    for key, rx in DEMOGRAPHIC:
        # A long consent paragraph that mentions "race" is still a consent.
        if rx.search(label) and not (len(label) > 160 and ATTEST.search(label)):
            return "demographic", key
    if PERSONAL.search(label):
        return "personal", next((key for key, rx in PERSONAL_KEYS if rx.search(label)), None)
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


def pick_source(options: list[str], company: str = "") -> str | None:
    """The choice that says you found the job on the company's own site, or
    failing that a job board, or else "Other"."""
    named = re.compile(rf"^{re.escape(company)}\b.*(site|page|careers?|jobs)", re.I) if company else None
    fair = [o for o in options if not NOT_SOURCE.search(o)]
    for test in ((lambda o: named and named.search(o)), OWN_SITE.search, JOB_BOARD.search, re.compile("^other\\b", re.I).search):
        for o in fair:
            if test(o.strip()):
                return o
    return None


def pick_refusal(options: list[str]) -> str | None:
    """The one choice that turns an offer down."""
    hits = [o for o in options if _norm(o) == "no"] or [o for o in options if REFUSE.search(o)]
    return hits[0] if len(hits) == 1 else None


LEVELS = [
    ("some", _rx(r"^some (college|university|undergrad)")),
    ("doctor", _rx(r"doctor|\bph\.?d")),
    ("master", _rx(r"master|\bm\.?(s|a|sc|eng|ba)\b|^graduate")),
    ("associate", _rx(r"associate|\ba\.s\b|\ba\.?a\b|(2|two).year")),
    ("bachelor", _rx(r"bachelor|\bb\.?(s|a|sc|eng)\b|undergrad|(4|four).year|college degree|university degree")),
    ("school", _rx(r"high.?school|\bged\b|secondary")),
]


def _level(text: str) -> str | None:
    return next((name for name, rx in LEVELS if rx.search(text.strip())), None)


def pick_degree(value: str, options: list[str], now: str = "") -> str | None:
    """The choice for this level of education, however the form words it.
    `now` is the degree you're still working on, if that's what `value` is:
    then "in progress" choices win, and ones that say it's finished are out."""
    hits = [o for o in options if _level(value) and _level(o) == _level(value)]
    if now:
        hits = [o for o in hits if UNDERWAY.search(o) or re.search(r"current|candidate", o, re.I)] or [
            o for o in hits if not re.search(r"complet|earned|obtained|graduated|conferred|awarded", o, re.I)]
    if not hits:
        return None
    return match_option(value, hits) or (now and match_option(now, hits)) or min(hits, key=len)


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
