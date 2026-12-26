"""Decides, in code, which questions the model may answer at all.

The model never sees questions in the "leave for you" categories, so a prompt
mistake (or a hostile form) can't make it answer them."""

import re


def _rx(p):
    return re.compile(p, re.IGNORECASE)


# Never filled, even if asked nicely.
BLOCKED = _rx(r"\bssn\b|social security|national id|passport|"
              r"driver.?s? licen|bank account|routing number|credit card|\bpassword\b|mother.?s maiden")
# Filled only from the date you put in Profile, never worked out.
BIRTH = _rx(r"date of birth|\bdob\b|birth ?date|birthday|\bbirth (month|day|year)\b|(month|day|year)( and (day|month|year))? of (your )?birth|\bborn\b")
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
ATTEST = _rx(r"\bapplication consent\b|\bi (hereby )?(certify|attest|acknowledge|agree|consent|confirm|declare|understand|have read)|"
             r"do you (agree|consent|acknowledge)|privacy (policy|notice|statement)|terms (of|and)|"
             r"\bsignature\b|arbitration|attestation|by (checking|selecting|clicking|submitting)|personal data|"
             r"true (and|,) (correct|complete|accurate)|data (processing|protection|retention)|\bgdpr\b|candidate notice")
# Family at the company. "Did your parents finish college?" is not this.
_KIN = r"\b(parents?(?! (compan|organi[sz]|corp|entit|firm))|mother|father|mom|dad|siblings?|brothers?|sisters?|spouse|domestic partner|immediate family)\b"
RELATIVES = _rx(rf"\brelated to (any|an|a|some)|\brelatives?\b|family members?|{_KIN}.{{0,120}}\b(work|employ)|\b(work|employ)\w*\b.{{0,60}}{_KIN}|"
                r"\bknow any(one|body)?\b.{0,60}\b(work|employ)")
# Stories and skills, not a fact about you: "Describe a conflict you resolved", "Can you meet tight deadlines?"
_STORY = r"^(?!.*\b(tell (us|me) about|describe (a|an|how)|how (do|did|would) you|a time|example|resolv\w+|handl\w+|meet(ing)?|tight|manag\w+|prioriti\w+)\b)"
CONFLICT = _rx(r"conflicts? of interest|" + _STORY + r".*(\b(any|potential|possible|perceived|schedul\w*|time|known|other) conflicts?\b|"
               r"\b(any|other|prior|existing|schedul\w*) commitments?\b)")
OFFERS = _rx(r"offer deadline|" + _STORY + r".*(\b(any|other|competing|outstanding|pending|existing|active|additional) ((job|internship|employment|full.?time) )?offers?\b|"
             r"\b(any|other|upcoming|pending|competing|decision|existing|outstanding)\b.{0,50}\bdeadlines?\b|\bdeadlines?\b.{0,40}\b(we should|to consider|aware of))")
REFERRED = _rx(r"\breferred (to|by)\b|\byou\b.{0,20}\breferred\b|\breferred you\b|\bemployee referral|\breferr(er|al)\W?s? (name|e-?mail)|name of .{0,40}\breferr")
# Which profile answer settles each fact only you know. First match wins.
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
    ("relatives", RELATIVES),
    ("conflict", CONFLICT),
    ("contact_employer", _rx(r"contact (your|any) (current|present|previous) employer")),
    ("notice", _rx(r"notice period")),
    ("offers", OFFERS),
    ("pay", _rx(r"salary|compensation (expect|require)|desired (pay|compensation)|pay (rate|expectation|range)|hourly rate|rate of pay")),
    ("terminated", _rx(r"terminated|dismissed|disciplinary|fired from|asked to resign")),
    ("referred", REFERRED),
    (None, _rx(r"criminal|debarred")),  # no profile answer covers these
]
# When you've said No to one of these, a plain question about it gets No without asking the model.
NO_KEYS = {"criminal", "noncompete", "government", "relatives", "conflict", "offers", "terminated", "referred"}
_ASKS = _rx(r"^\W*(have|has|had|are|is|was|were|do|does|did|will|would|any)\b")
# Wording where No could mean the opposite, or refuse something.
_TWIST = _rx(r"\b(not|never|no|none|free|clear|without|than|unless|except|able|willing|agree|understand|consent|confirm|acknowledge|comply|certify|disclose|authori[sz]e)\b|n[\u2019']t\b")
_LISTS = _rx(r"^\W*(please )?(list|share|describe|provide|name|specify|indicate|tell us|let us know|what|which|who|any)\b")
FOLLOW_UP = _rx(r"^\W*if (yes|so|you (answered|selected|responded|chose|said) [\"\u201c']?yes)\b")


def says_no(key: str, label: str) -> bool:
    """Is this one plain question that "No" answers truthfully, given that the
    profile says No on this topic?"""
    text = re.sub(r"\b(inc|corp|ltd|co|llc)\.", r"\1", re.sub(r"\bu\.s\.?", "US", label, flags=re.I), flags=re.I)
    asked = [q for q in re.findall(r"[^.?!:;]+\?", text) if not re.match(r"\W*if\b", q, re.I)] if "?" in text else re.split(r"[.!;]", text)[:1]
    topic = dict(PERSONAL_KEYS)[key]
    return len(asked) == 1 and bool(_ASKS.search(asked[0]) and topic.search(asked[0])) and not _TWIST.search(asked[0]) and (
        key != "relatives" or bool(re.search(r"\b(work|employ|relat|affiliat)", asked[0], re.I)))


def none_to_list(key: str, label: str) -> str:
    """What to write where a form wants details of something you don't have."""
    if FOLLOW_UP.search(label) or re.match(r"\W*if\b", label, re.I) or key == "referred":
        return "N/A"
    return "None" if key in ("relatives", "conflict", "offers") and _LISTS.search(label) else ""


EDUCATION = _rx(r"highest\b.{0,40}\b(education|degree|qualification)|\b(level|degree) of education|\beducation(al)? (level|attainment)")
# About that degree, not its level: "What was the major of your highest degree?"
NOT_LEVEL = _rx(r"^\W*if\b|\b(major|field|institution|university|gpa|grade|date|year|when|where|discipline|subject|name)\b|(?<!high )\bschool\b")
# Asks about a degree you already have, not the one you're working on.
FINISHED = _rx(r"complet|attained|earned|obtained|achieved|received|finished|conferred|awarded|\bhold\b")
UNDERWAY = _rx(r"pursuing|in progress|working (on|toward)|enrolled|current(ly)? (stud|attend)|expect")
ESSENTIAL = _rx(r"\bable to perform\b.{0,60}\b(functions?|duties|job)\b|perform the essential (functions|duties)")
SOURCE = _rx(r"^(?!if\b).*\b((how|where) (did|have) you (\w+ )?(hear|heard)\b|"
             r"(how|where) (did|have|were) you (\w+ )?(learn|learned|find out|found out|become aware|made aware|come across|discover|discovered)\b(?! (to|how)\b)|"
             r"(how|where) (did|have) you (\w+ )?(find|found|see|seen)\b.{0,60}\b(us|job|role|position|opportunit\w*|posting|opening|vacancy|internship|program|listing|ad)\b)|"
             r"^hear about (us|this)|^((application|recruiting|recruitment|referral|candidate|job) )?source( of (candidate|application|applicant))?$")
# "If other, please specify", right after that question or naming it.
SOURCE_MORE = _rx(r"^\W*(if\b.{0,40}\bother\b|please (specify|elaborate)|other\b.{0,20}\bspecify)")
# The company's own site first, then a job board, "Other", LinkedIn, or any neutral choice.
OWN_SITE = _rx(r"career'?s? ?-?(web)?(site|page|portal)|career'?s? (web ?site|web ?page)|careers$|(company|corporate|employer|our|official)\b.{0,25}(web ?site|web ?page|site|page|careers?)|"
               r"jobs? (page|web ?site)|^(the )?(web ?site|careers?)$|\.com$|\bweb ?site$")
JOB_BOARD = _rx(r"job ?-?(board|site|posting|search)|online (posting|ad)|^(internet|online)( search)?$")
# Never picked: these name a person, school, club or event that could be checked.
NOT_SOURCE = _rx(r"universit|college|campus|school|professor|faculty|\bfairs?\b|event|conference|hackathon|meet-?up|info(rmation)? session|webinar|referr|friend|family|"
                 r"agency|recruiter|internal|employee|current|former|alum|\bclubs?\b|societ|associat|organi[sz]ation|student|network|communit|fellow|scholar|"
                 r"ambassador|partner|diversity|women|\b(ghc|nsbe|shpe|swe|acm|ieee|wics|afrotech)\b|grace hopper|word of mouth|contacted")
NAMED_SITE = _rx(r"social|linkedin|indeed|glassdoor|handshake|built ?in|monster|ziprecruiter|dice|google|facebook|instagram|twitter|youtube|tiktok|github|reddit")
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
    ("major", _rx(r"^(field|area|course) of study$|^major$|^discipline$")),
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
    if BIRTH.search(label):
        return "birth", None
    if field["kind"] == "checkbox" and DECLINE.search(label):
        return "opt_in", None  # "I decline to answer these": your call
    if SOURCE.search(label) and not (field.get("options") and all(AGREE.search(o) or REFUSE.search(o) for o in field["options"])):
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
    for key, rx in PERSONAL_KEYS:
        # "...sponsorship (H-1B, spouse visa)?" is about your visa, not your family.
        if rx.search(label) and not (key in ("relatives", "conflict", "offers", "referred") and ELIGIBILITY.search(label)):
            return "personal", key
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
    """The company's own site, or else a job board, "Other", LinkedIn, or any
    choice that doesn't name a person, school, club or event."""
    named = re.compile(rf"^{re.escape(company)}\b.*(site|page|careers?|jobs|\.com)", re.I) if company else None
    fair = [o for o in options if o.strip() and not NOT_SOURCE.search(o) and not re.match(r"\W*(select|choose|please|no items|none|n/?a\b)", o, re.I)]
    plain = [o for o in fair if not NAMED_SITE.search(o)]
    for test, among in ((lambda o: named and named.search(o), fair), (OWN_SITE.search, plain), (JOB_BOARD.search, plain),
                        (re.compile(r"^other\b", re.I).search, fair), (re.compile("linked ?in", re.I).search, fair),
                        (NAMED_SITE.search, fair), (lambda o: True, fair)):
        for o in among:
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


MONTHS = "january february march april may june july august september october november december".split()


def month_year(text: str) -> tuple[int, int] | None:
    """(9, 2025) from "9 2025", "09/2025", "2025-09" or "Sept. 2025"."""
    year = re.search(r"\b(19|20)\d\d\b", text)
    if not year:
        return None
    rest = text[:year.start()] + " " + text[year.end():]
    word = re.search(r"\b(" + "|".join(m[:3] for m in MONTHS) + r")[a-z]*", rest, re.I)
    digits = re.search(r"\d+", rest)
    month = next(i for i, m in enumerate(MONTHS, 1) if m.startswith(word.group(1).lower())) if word else int(digits.group()) if digits else 0
    return (month, int(year.group())) if 1 <= month <= 12 else None


# Which part of a form we're in, from the question above. A bare "Start date"
# means college after "School", and a job after "Company".
_COLLEGE = _rx(r"^(name of )?(school|college|university|institution)\b|^degree|^(field|area|course) of study|^major|^minor|^discipline|\bgpa\b|^overall result|^education")
_JOB = _rx(r"^(company|employer|job title|position|title|role description|organi[sz]ation)\b")
_BARE_DATE = _rx(r"^\W*(start|end|from|to|first|last|begin\w*|dates? attended|month|year|expected|actual|graduat\w*|i currently|current(ly)?)\b")
_GRADUATION = _rx(r"^(?!.*\b(high school|if|after|before|since|until)\b)(.*\b(when|what|expected|anticipated|estimated)\b.{0,40}\bgraduat(e|ion|ing)\b|graduation\b.{0,20}\b(date|month|year|term)\b)")


def form_part(label: str, before: str) -> str:
    """"college", "job" or "", given the question and the part it follows."""
    return "job" if _JOB.search(label) else "college" if _COLLEGE.search(label) else before if _BARE_DATE.search(label) else ""


def college_date(field: dict, part: str) -> tuple[str, str] | None:
    """(profile key, "month" | "year" | "both") if this asks when you started or
    finish college."""
    label, name = field["label"], field.get("name", "")
    if field["kind"] not in ("text", "select", "listbox", "combobox") or len(label) > 100 or re.search(
            r"work|employ|job|certif|licen|language|signed", name, re.I) or re.search(r"\bday\b", label.split("\u2014")[-1], re.I):
        return None
    graduation = bool(_GRADUATION.search(label))
    if not graduation:
        if part == "job" or not (part == "college" or re.search(r"^education|attended|^(start|end)-(month|year)--0$", name, re.I)
                                 or re.search(r"\b(school|college|university|education|degree|attend(ed|ance)?)\b", label, re.I)):
            return None
        if re.search(r"high school", label, re.I) or not re.search(r"\b(date|dates|month|year|from|to)\b", label, re.I):
            return None
    own, source = label.split("\u2014")[0], None
    for text in (own, name):  # the label first; Workday's names say firstYearAttended
        if graduation or re.search(r"\b(end|last|finish|complet\w*|graduat\w*|expected)\b|^\W*to\b|^end|lastYear", text, re.I):
            source = "graduation"
        elif re.search(r"\b(start|began|begin|enroll?ed|first)\b|^\W*from\b|^start|firstYear", text, re.I):
            source = "education_start"
        if source:
            break
    if not source:
        return None
    asked = label.split("\u2014")[-1]
    month, year = re.search(r"\bmonth\b|\bmm\b", asked, re.I), re.search(r"\byear\b|\byyyy\b", asked, re.I)
    return source, "month" if month and not year else "year" if year and not month else "both"


def birth_part(date: str, field: dict) -> str | None:
    """Your date of birth (YYYY-MM-DD in Profile) the way this box takes it."""
    m = re.fullmatch(r"\s*(\d{4})-(\d\d?)-(\d\d?)\s*", date) or None
    if m:
        year, month, day = map(int, m.groups())
    elif m := re.fullmatch(r"\s*(\d\d?)/(\d\d?)/(\d{4})\s*", date):
        month, day, year = map(int, m.groups())
    else:
        return None
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    asked, options = field["label"].split("\u2014")[-1].strip(), field.get("options") or []
    if re.fullmatch(r"(birth )?(month|mm)", asked, re.I):
        return pick_month(month, options) if options else f"{month:02}"
    for name, n in (("day|dd", day), ("year|yyyy", year)):
        if re.fullmatch(rf"(birth )?({name})", asked, re.I):
            return next((o for o in options if re.fullmatch(rf"0*{n}", o.strip())), None) if options else f"{n:02}"
    return None if options else f"{year}-{month:02}-{day:02}" if field.get("inputType") == "date" else f"{month:02}/{day:02}/{year}"


def pick_month(month: int, options: list[str]) -> str | None:
    """September, Sep, 9, 09 or "09 - September", whichever the list uses."""
    name = MONTHS[month - 1]
    hits = [o for o in options if (w := re.findall(r"[a-z]+", o.lower())) and any(len(x) >= 3 and name.startswith(x) for x in w)
            or not w and re.findall(r"\d+", o) and int(re.findall(r"\d+", o)[0]) == month]
    return hits[0] if len(hits) == 1 else None


def write_date(field: dict, when: tuple[int, int], ask: str) -> str | None:
    """The date the way this box takes it, or None if none of its choices fit."""
    (month, year), options = when, field.get("options") or []
    if options:
        if ask == "month":
            return pick_month(month, options)
        if ask == "both" and (hits := [o for o in options if len(re.findall(r"\d{4}", o)) == 1 and month_year(o) == when]):
            return hits[0] if len(hits) == 1 else None
        return next((o for o in options if o.strip() == str(year)), None)
    if field["kind"] != "text":  # a list that couldn't be read yet
        return {"month": MONTHS[month - 1].title(), "year": str(year)}.get(ask, f"{MONTHS[month - 1].title()} {year}")
    kind = field.get("inputType")
    if ask == "both":
        if kind == "date" or re.search(r"\bdd\b", field["label"], re.I):
            return None  # wants a day too
        return f"{year}-{month:02}" if kind == "month" else f"{MONTHS[month - 1].title()} {year}" if re.search(r"\bwhen\b|\?", field["label"], re.I) else f"{month:02}/{year}"
    return f"{month:02}" if ask == "month" else str(year)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+#%.]+", " ", s.lower()).strip()


def same_text(a: str, b: str) -> bool:
    return _norm(a) == _norm(b)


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
