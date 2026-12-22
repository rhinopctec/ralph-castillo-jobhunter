"""The verified fact library: the only source of claims for resumes and drafts."""
import json
import os
import re
from pathlib import Path

TRACKS = ("senior", "support")
FACTS_PATH = Path(os.getenv("FACTS_PATH", Path(__file__).resolve().parent.parent / "candidate" / "facts.json"))


class FactsError(ValueError):
    pass


def validate_facts(facts):
    """Raise FactsError with a readable reason if the library cannot be used."""
    if not isinstance(facts, dict):
        raise FactsError("The fact library must be a JSON object.")
    for key in ("name", "contact", "tracks", "experience", "certifications", "in_progress", "education", "military"):
        if key not in facts:
            raise FactsError(f"Missing section: {key}")
    placeholder = re.search(r"\[[^\]\"{}]{1,60}\](?!\s*[,}\]])", _all_text(facts))
    if placeholder:
        raise FactsError(f"Unfinished placeholder in the text: {placeholder.group(0)}")
    try:
        for track in TRACKS:
            assert all(facts["tracks"][track][k] for k in ("label", "headline", "summary", "skills", "file_name"))
            assert re.fullmatch(r"[A-Za-z0-9_-]+", facts["tracks"][track]["file_name"])
            build_resume(facts, track)
        ids = [b["id"] for e in facts["experience"] for b in e["bullets"]]
        assert len(ids) == len(set(ids))
        assert all(facts["contact"][k] for k in ("email", "phone", "location"))
    except (KeyError, TypeError, AttributeError, AssertionError) as exc:
        raise FactsError(f"The fact library has a missing, duplicate or badly formed entry ({type(exc).__name__}: {exc}).") from exc
    return facts


def _all_text(value):
    if isinstance(value, dict):
        return "\n".join(_all_text(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(_all_text(v) for v in value)
    return str(value)


def load_default_facts():
    return validate_facts(json.loads(FACTS_PATH.read_text(encoding="utf-8")))


def bullets_for(facts, track):
    """[(role, [(bullet_id, text), ...]), ...] in resume order."""
    return [(role, [(b["id"], b[track]) for b in role["bullets"] if b.get(track)]) for role in facts["experience"]]


def build_resume(facts, track, summary=None, bullet_ids=None, wording=None):
    """A render-ready resume. bullet_ids also sets the order within each role. wording: {id: text} for rewording the owner has seen."""
    wording = wording or {}
    if track not in TRACKS:
        raise FactsError(f"Unknown resume version: {track}")
    t = facts["tracks"][track]
    roles = []
    for role, bullets in bullets_for(facts, track):
        chosen = bullets
        if bullet_ids is not None:
            known = dict(bullets)
            chosen = [(i, known[i]) for i in dict.fromkeys(bullet_ids) if i in known] or bullets[:1]
        roles.append({**{k: role.get(k, "") for k in ("title", "company", "dates", "note")}, "bullets": [wording.get(i, text) for i, text in chosen]})
    m = facts["military"]
    return {
        "name": facts["name"], "contact": facts["contact"], "headline": t["headline"], "tagline": t.get("tagline", ""),
        "summary": summary or t["summary"], "skills_heading": t.get("skills_heading", "Skills"),
        "skills": [(s["label"], s["items"]) for s in t["skills"]], "roles": roles,
        "military": {**{k: m.get(k, "") for k in ("title", "company", "dates", "note")}, "bullets": m["bullets"][track]},
        "certifications": facts["certifications"][track], "in_progress": facts["in_progress"], "education": facts["education"],
    }


NUMBER = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\s?(?:%|\+|M\b|K\b)?")
# Credentials and terms that recruiters filter on. Mentioning one that is not in the library is a false claim.
CREDENTIALS = ["CISSP", "CISM", "CISA", "Security+", "Network+", "CySA+", "CASP+", "PenTest+", "CCNA", "CCNP", "CEH", "OSCP",
               "GIAC", "GCIH", "GCIA", "ITIL", "PMP", "MCSE", "MCSA", "SC-100", "SC-200", "SC-300", "SC-400", "AZ-104", "AZ-305",
               "AZ-500", "MS-102", "MD-102", "MS-900", "Bachelor", "Master's", "degree", "security clearance", "Secret clearance", "FERPA", "HIPAA", "SOC 2",
               "ISO 27001", "PCI", "NIST", "CMMC"]


def _norm(number):
    return re.sub(r"[\s,]", "", number).rstrip("+")


def check_claims(text, facts, names=()):
    """Warnings for claims in a draft that the library does not support. names: the job's title and company, which are not claims."""
    for name in filter(None, names):
        text = text.replace(name, " ")
    warnings = []
    library = _all_text(facts)
    known = {_norm(n) for n in NUMBER.findall(library)}
    for raw in dict.fromkeys(NUMBER.findall(text)):
        if _norm(raw) not in known:
            warnings.append(f"The figure “{raw.strip()}” is not in your fact library.")
    completed = "\n".join(facts["certifications"]["senior"] + facts["certifications"]["support"] + facts["education"])
    in_progress = "\n".join(facts["in_progress"])
    for term in CREDENTIALS:
        pattern = re.compile(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", re.I)
        if not pattern.search(text) or pattern.search(completed):
            continue
        if pattern.search(in_progress):
            for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
                if pattern.search(sentence) and not re.search(r"progress|studying|preparing|pursuing|working toward", sentence, re.I):
                    warnings.append(f"“{term}” is in progress, but the text does not say so.")
                    break
        elif not pattern.search(library):
            warnings.append(f"“{term}” is not in your fact library.")
    if re.search(r"\[[^\]]{1,60}\]", text):
        warnings.append("There is an unfinished [placeholder] in the text.")
    return warnings


def safe_rewording(original, new, role):
    """True when a reworded bullet adds no figure, name or credential that the original and its role do not have."""
    full = f"{original} {role['title']} {role['company']}"
    source = full.lower()
    if len(new.split()) < 4 or "\n" in new.strip() or len(new) > len(original) * 1.5 + 60 or re.search(r"\[[^\]]*\]", new):
        return False
    if not {_norm(n) for n in NUMBER.findall(new)} <= {_norm(n) for n in NUMBER.findall(full)}:
        return False
    if any(re.search(r"(?<![\w-])" + re.escape(c.lower()) + r"(?![\w-])", new.lower()) and c.lower() not in source for c in CREDENTIALS):
        return False
    names = re.findall(r"[A-Za-z][\w+#]*", new)[1:]  # the first word has a capital anyway
    return all(w.lower() in source for w in names if any(c.isupper() for c in w) and w != "IT")
