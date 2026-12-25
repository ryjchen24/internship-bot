"""Your details, resume text, and remembered answers."""

import json

from . import config, policy

# (key, label, group, choices). Blank means "leave that question for me".
YES_NO = ["", "Yes", "No"]
FIELDS = [
    ("first_name", "First name", "Basics", None),
    ("last_name", "Last name", "Basics", None),
    ("preferred_name", "Preferred name (if different)", "Basics", None),
    ("email", "Email", "Basics", None),
    ("phone", "Phone", "Basics", None),
    ("phone_type", "Phone type", "Basics", ["", "Mobile", "Home", "Work"]),
    ("address", "Street address", "Basics", None),
    ("address2", "Apartment / unit", "Basics", None),
    ("city", "City", "Basics", None),
    ("state", "State", "Basics", None),
    ("zip", "ZIP code", "Basics", None),
    ("county", "County", "Basics", None),
    ("country", "Country", "Basics", None),
    ("linkedin", "LinkedIn URL", "Links", None),
    ("github", "GitHub URL", "Links", None),
    ("website", "Website / portfolio URL", "Links", None),
    ("school", "School (full name)", "Education", None),
    ("degree", "Degree (e.g. Bachelor of Science)", "Education", None),
    ("major", "Major", "Education", None),
    ("minor", "Minor", "Education", None),
    ("gpa", "GPA (e.g. 3.8/4.0)", "Education", None),
    ("education_start", "Started (month year)", "Education", None),
    ("graduation", "Expected graduation (month year)", "Education", None),
    ("class_year", "Current year (e.g. Sophomore)", "Education", None),
    ("enrolled", "Currently enrolled in a degree program?", "Education", YES_NO),
    ("returning", "Going back to school after the internship?", "Education", YES_NO),
    ("education_level", "Highest level of education, counting the degree you're in now", "Education",
     ["", "High school diploma or GED", "Some college", "Associate's degree", "Bachelor's degree", "Master's degree", "Doctorate"]),
    ("education_done", "Highest degree or diploma already finished", "Education",
     ["", "High school diploma or GED", "Some college", "Associate's degree", "Bachelor's degree", "Master's degree"]),
    ("us_authorized", "Legally authorized to work in the US?", "Work eligibility", YES_NO),
    ("needs_sponsorship", "Need visa sponsorship now or in the future?", "Work eligibility", YES_NO),
    ("citizenship", "Citizenship / visa status", "Work eligibility", None),
    ("over_18", "18 or older?", "Work eligibility", YES_NO),
    ("us_person", "US person for export rules? (citizen, green card holder, refugee or asylee)", "Work eligibility", YES_NO),
    ("restricted_country", "Citizen or resident of Cuba, Iran, North Korea or Syria?", "Work eligibility", YES_NO),
    ("clearance", "Security clearance you hold now", "Work eligibility",
     ["", "None", "Public Trust", "Confidential", "Secret", "Top Secret", "Top Secret/SCI"]),
    ("clearance_eligible", "Able and willing to get a US security clearance?", "Work eligibility", YES_NO),
    ("criminal", "Ever convicted of a crime or felony?", "Background", YES_NO),
    ("background_check", "OK with background and reference checks?", "Background", YES_NO),
    ("drug_test", "OK with a drug test?", "Background", YES_NO),
    ("noncompete", "Under a non-compete or other contract that limits your work?", "Background", YES_NO),
    ("relatives", "Parents, relatives or close friends at companies you apply to?", "Background", YES_NO),
    ("referred", "Referred by someone at the company?", "Background", YES_NO),
    ("government", "You or close family a government official?", "Background", YES_NO),
    ("conflict", "Any conflict of interest, or a scheduling conflict?", "Background", YES_NO),
    ("terminated", "Ever fired or asked to resign?", "Background", YES_NO),
    ("essential_functions", "Able to do the job's essential duties, with or without accommodation?", "Background", YES_NO),
    ("contact_employer", "May they contact your current employer?", "Background", YES_NO),
    ("relocate", "Willing to relocate?", "Preferences", YES_NO),
    ("onsite", "Willing to work on-site?", "Preferences", YES_NO),
    ("travel", "Willing to travel for work?", "Preferences", YES_NO),
    ("transport", "Have reliable transportation?", "Preferences", YES_NO),
    ("full_time", "Can work 40 hours a week during the internship?", "Preferences", YES_NO),
    ("terms", "Terms you want (e.g. Summer 2027)", "Preferences", None),
    ("available_from", "Available from (e.g. May 17, 2027)", "Preferences", None),
    ("available_until", "Available until (e.g. August 20, 2027)", "Preferences", None),
    ("weeks", "Weeks you can work (e.g. 12)", "Preferences", None),
    ("notice", "Notice period for your current job (e.g. None)", "Preferences", None),
    ("pay", "Desired hourly pay (e.g. 45)", "Preferences", None),
    ("offers", "Any outstanding offers or deadlines?", "Preferences", YES_NO),
    ("office_choices", "Preferred locations, best first", "Preferences", None),
    ("languages", "Languages you speak, and how well", "Preferences", None),
    ("talent_community", "Join a company's talent community when asked?", "Preferences", YES_NO),
    ("heard_from", "\"How did you hear about us?\"", "Preferences", None),
    ("pronouns", "Pronouns", "Voluntary questions", None),
    ("gender", "Gender", "Voluntary questions", None),
    ("race", "Race / ethnicity", "Voluntary questions", None),
    ("hispanic", "Hispanic or Latino?", "Voluntary questions", ["", "Yes", "No", "Decline to answer"]),
    ("orientation", "Sexual orientation", "Voluntary questions", None),
    ("transgender", "Transgender?", "Voluntary questions", ["", "Yes", "No", "Decline to answer"]),
    ("veteran", "Veteran status", "Voluntary questions", None),
    ("disability", "Disability status", "Voluntary questions", None),
]
KEYS = [f[0] for f in FIELDS]
LABELS = {f[0]: f[1] for f in FIELDS}
DEFAULTS = {
    "country": "United States",
    "phone_type": "Mobile",
    "heard_from": "Company careers page",  # else their job board
    "education_level": "Bachelor's degree",
    "talent_community": "No",
    "relatives": "No",
    "referred": "No",
    "conflict": "No",
    "offers": "No",
    "about": "",             # free text the drafts can draw on
    "cover_letter": "when_offered",  # when_offered | when_required | never
    "accept_terms": False,   # tick privacy/terms/certify boxes for me
    "sign_name": False,      # type my name where a form wants a signature
}


def load() -> dict:
    data = {k: "" for k in KEYS} | DEFAULTS
    try:
        data |= json.loads(config.PROFILE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        pass
    return data


def save(updates: dict) -> dict:
    data = load()
    for k, v in updates.items():
        if k in ("accept_terms", "sign_name"):
            data[k] = bool(v)
        elif k in KEYS or k in DEFAULTS:
            data[k] = str(v).strip()
    tmp = config.PROFILE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
    tmp.chmod(0o600)
    tmp.replace(config.PROFILE_FILE)
    return data


def resume_path():
    files = sorted(config.FILES_DIR.glob("resume/*"))
    return files[0] if files else None


def set_resume(filename: str, content: bytes):
    folder = config.FILES_DIR / "resume"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    name = "".join(c for c in filename if c.isalnum() or c in " ._-()").strip(" .") or "resume.pdf"
    path = folder / name
    path.write_bytes(content)
    path.chmod(0o600)
    return path


def resume_text() -> str:
    path = resume_path()
    if not path or path.suffix.lower() != ".pdf":
        return ""
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError
    try:
        return "\n".join(p.extract_text() or "" for p in PdfReader(path).pages).strip()
    except (PyPdfError, OSError, ValueError):
        return ""


def missing_basics(p: dict) -> list[str]:
    need = [("first_name", "first name"), ("last_name", "last name"), ("email", "email"), ("phone", "phone")]
    out = [label for k, label in need if not p.get(k)]
    if not resume_path():
        out.append("resume")
    return out


def facts(p: dict) -> dict:
    """Non-empty profile values under readable names, for the model."""
    labels = {k: label for k, label, _, _ in FIELDS}
    p = dict(p)
    for k in ("education_start", "graduation"):  # "9 2025" is easy to misread
        if when := policy.month_year(p.get(k) or ""):
            p[k] = f"{policy.MONTHS[when[0] - 1].title()} {when[1]}"
    return {labels[k]: p[k] for k in KEYS if p.get(k)}
