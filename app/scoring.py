"""Scores a posting against both resume versions, so support and senior roles compete on equal terms."""
import re

from . import config

TERMS = {
    "senior": ["microsoft sentinel", "siem", "defender xdr", "microsoft defender", "entra", "conditional access", "zero trust", "incident response",
               "threat hunting", "vulnerability management", "identity and access management", "iam", "azure", "kql", "soc", "security operations",
               "governance", "cybersecurity", "information security", "microsoft 365", "risk assessment", "cloud security"],
    "support": ["help desk", "helpdesk", "service desk", "desktop support", "it support", "technical support", "end user", "end-user", "troubleshoot",
                "troubleshooting", "active directory", "microsoft 365", "office 365", "intune", "windows", "tier 1", "tier 2", "tier i", "tier ii",
                "ticketing", "a+", "hardware", "onboarding", "bilingual", "entra"],
}
TITLES = {
    "senior": re.compile(r"cyber|information security|infosec|\bsecurity (?:engineer|analyst|architect|consultant|manager|operations|lead|specialist|administrator|director)|\bsoc\b|\bsiem\b|\biam\b|identity|incident respon|threat|sentinel|\bciso\b|(?:infrastructure|it) (?:manager|director)|cloud security", re.I),
    "support": re.compile(r"help ?desk|service ?desk|desktop|\bit support|tech(?:nical)? support|\bit (?:technician|specialist|analyst|associate|administrator)|support (?:technician|specialist|analyst|engineer)|systems? administrator|sys ?admin|end.user", re.I),
}
JUNIOR = re.compile(r"\b(?:junior|jr|intern|internship|entry.level|apprentice|trainee)\b", re.I)
SENIOR = re.compile(r"\b(?:senior|sr|staff|principal|lead|manager|director|head|vp|chief|architect|consultant)\b", re.I)
OFF_TARGET = re.compile(r"\b(?:sales|account executive|account manager|recruiter|marketing|counsel|attorney|security guard|security officer|loss prevention|armed|nurse|designer)\b", re.I)
NOT_REMOTE = re.compile(r"\b(?:not|no|non|isn't|cannot be|without)[ -]+(?:a |an |be |offer |fully |currently )*remote|remote (?:work |working )?(?:is |are )?not (?:available|possible|offered|permitted)|\b(?:on-?site|in-?office) only\b", re.I)
REMOTE = re.compile(r"\b(?:fully|100%|completely|entirely)[ -]remote|remote[ -](?:first|position|role|job|opportunity|eligible|based)|\b(?:is|this is a|work(?:ing)?) remote(?:ly)?\b|work from home|work from anywhere|anywhere in the (?:us|u\.s\.|united states)", re.I)


SHIFTS = re.compile(r"\b(?:overnight|graveyard|night shift|weekend|rotating shift|rotational shift|evening shift|(?:2nd|3rd|second|third) shift|24/7|24x7)", re.I)
TEMPORARY = re.compile(r"\b(?:temp|temporary|contract|contractor|contract-to-hire|temp-to-hire|c2h|w2 contract|seasonal)\b", re.I)
URGENT = re.compile(r"\b(?:immediate(?:ly)? (?:start|hire|hiring|opening|need)|start immediately|urgent(?:ly)? (?:hiring|need)|hiring now|asap)\b", re.I)
HOURLY = re.compile(r"\$\s?(\d{1,3}(?:\.\d{1,2})?)(?:\s?(?:-|–|to)\s?\$?\s?(\d{1,3}(?:\.\d{1,2})?))?\s?(?:/|per|an|a)?\s?(?:hour|hourly|hr)\b", re.I)


def preference_points(title, description, pay="", kind=""):
    """Support roles only: favour the shifts, contract types and quick starts the owner accepts, and mark down pay below the floor."""
    text = f"{title}\n{kind}\n{pay}\n{description}"
    points = 5 * bool(SHIFTS.search(text)) + 5 * bool(TEMPORARY.search(f"{title}\n{kind}") or re.search(r"contract[- ]to[- ]hire|temp[- ]to[- ]hire|\b\d+[- ]month contract", text, re.I)) + 5 * bool(URGENT.search(text))
    rates = [float(high or low) for low, high in HOURLY.findall(text)]
    floor = config.integer("SUPPORT_MIN_HOURLY", 18)
    if rates and max(rates) < floor:
        points -= 40
    return points


PART_OFFICE = re.compile(r"\bhybrid (?:role|position|schedule|work|job|opportunity|environment|model)\b|\b(?:\d|one|two|three|four|five) days? (?:a|per|each) week (?:in|at|on)[ -](?:the |our )?(?:office|site)|\b(?:\d|one|two|three|four|five) days? (?:in[- ]office|on-?site)\b", re.I)


def is_remote(title, description, location="", workplace=""):
    """True only when the ad is clearly for fully remote work."""
    lower = description.lower()
    # The word checks come first because the patterns are slow on long ads.
    if ("remote" in lower or "only" in lower) and NOT_REMOTE.search(description):
        return False
    if any(w in lower for w in ("hybrid", "day")) and PART_OFFICE.search(description):
        return False
    if workplace in ("remote", "hybrid", "on-site", "onsite"):
        return workplace == "remote"
    where = f"{title} | {location}"
    if re.search(r"\bhybrid\b|\bon-?site\b", where, re.I):
        return False
    if re.search(r"\bremote\b|\banywhere\b", where, re.I) and not NOT_REMOTE.search(where):
        return True
    return any(w in lower for w in ("remote", "from home", "anywhere")) and bool(REMOTE.search(description))


def _has(term, text):
    return term in text and re.search(r"(?<![\w])" + re.escape(term) + r"(?![\w+])", text) is not None


def score_job(title, description, location="", workplace="", pay="", kind=""):
    """Return (score 0-100, remote, track)."""
    body = f"{title}\n{description}".lower()
    extra = [k.lower() for k in config.names("EXTRA_KEYWORDS")]
    scores = {}
    for track, terms in TERMS.items():
        points = min(45, 5 * sum(_has(t, body) for t in dict.fromkeys(terms + extra)))
        if TITLES[track].search(title):
            points += 40
        if track == "senior":
            points += 10 if SENIOR.search(title) else -25 if JUNIOR.search(title) else 0
        else:
            points += 10 if JUNIOR.search(title) or re.search(r"\btier (?:1|2|i|ii)\b|\bl[12]\b", title, re.I) else -15 if SENIOR.search(title) else 5
        if track == "support" and TITLES["support"].search(title):
            points += preference_points(title, description, pay, kind)
        if OFF_TARGET.search(title):
            points -= 50
        scores[track] = points
    track = max(scores, key=scores.get)
    remote = is_remote(title, description, location, workplace)
    return max(0, min(100, scores[track] + (5 if remote else 0))), remote, track
