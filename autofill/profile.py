"""Your details, resume text, and remembered answers."""

import json

from . import config

# (key, label, group, choices). Blank means "leave that question for me".
YES_NO = ["", "Yes", "No"]
FIELDS = [
    ("first_name", "First name", "Basics", None),
    ("last_name", "Last name", "Basics", None),
    ("preferred_name", "Preferred name (if different)", "Basics", None),
    ("email", "Email", "Basics", None),
    ("phone", "Phone", "Basics", None),
    ("address", "Street address", "Basics", None),
    ("city", "City", "Basics", None),
    ("state", "State", "Basics", None),
    ("zip", "ZIP code", "Basics", None),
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
    ("us_authorized", "Legally authorized to work in the US?", "Work eligibility", YES_NO),
    ("needs_sponsorship", "Need visa sponsorship now or in the future?", "Work eligibility", YES_NO),
    ("citizenship", "Citizenship / visa status", "Work eligibility", None),
    ("over_18", "18 or older?", "Work eligibility", YES_NO),
    ("relocate", "Willing to relocate?", "Preferences", YES_NO),
    ("onsite", "Willing to work on-site?", "Preferences", YES_NO),
    ("available_from", "Available from", "Preferences", None),
    ("available_until", "Available until", "Preferences", None),
    ("heard_from", "Default for \"How did you hear about us?\"", "Preferences", None),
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
DEFAULTS = {
    "country": "United States",
    "about": "",             # free text the drafts can draw on
    "cover_letter": "when_offered",  # when_offered | when_required | never
    "accept_terms": False,   # tick privacy/terms/certify boxes for me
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
        if k == "accept_terms":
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
    return {labels[k]: p[k] for k in KEYS if p.get(k)}
