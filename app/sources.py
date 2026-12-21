"""Job feeds that their owners publish for other programs. Nothing here visits Indeed, LinkedIn, ZipRecruiter, Glassdoor, Monster or CareerBuilder."""
import html
import json
import re
import time
from functools import partial
from urllib.parse import quote_plus
from xml.etree import ElementTree

import requests

from . import alerts, config

TIMEOUT = 20
HEADERS = {"User-Agent": "JobHunter/2.0"}
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def to_text(markup):
    """Turn feed HTML (Greenhouse escapes it once more) into readable plain text."""
    markup = html.unescape(markup or "")
    markup = re.sub(r"(?is)<(script|style).*?</\1>", " ", markup)
    markup = re.sub(r"(?i)<li[^>]*>", "\n- ", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(?:p|div|h[1-6]|ul|ol)>", "\n", markup)
    plain = html.unescape(re.sub(r"<[^>]+>", " ", markup)).replace("\xa0", " ")
    plain = re.sub(r"[ \t]+", " ", plain).replace("\x00", "")
    return re.sub(r"\s*\n\s*(?:\n\s*)*", "\n", plain).strip()


def _get(url, **params):
    r = requests.get(url, params=params, timeout=TIMEOUT, headers=HEADERS)
    r.raise_for_status()
    return r.json()


def greenhouse_jobs(board):
    base = f"https://boards-api.greenhouse.io/v1/boards/{board}"
    company = _get(base).get("name") or board
    jobs = []
    for j in _get(f"{base}/jobs?content=true").get("jobs", []):
        jobs.append({"source": "greenhouse", "board": board, "external_id": str(j.get("id")), "title": j.get("title") or "", "company": company,
                     "location": (j.get("location") or {}).get("name") or "", "description": to_text(j.get("content")), "url": j.get("absolute_url") or "", "workplace": ""})
    return jobs


def lever_jobs(site):
    jobs = []
    for j in _get(f"https://api.lever.co/v0/postings/{site}?mode=json"):
        cat, pay = j.get("categories") or {}, j.get("salaryRange") or {}
        parts = [j.get("descriptionPlain") or ""] + [f"{x.get('text', '')}\n{to_text(x.get('content'))}" for x in j.get("lists") or []] + [j.get("additionalPlain") or ""]
        job = {"source": "lever", "board": site, "external_id": str(j.get("id")), "title": j.get("text") or "", "company": site.replace("-", " ").title(),
               "location": cat.get("location") or "", "description": "\n\n".join(p for p in parts if p.strip()).replace("\x00", ""),
               "url": j.get("hostedUrl") or "", "workplace": j.get("workplaceType") or "", "employment_type": cat.get("commitment") or "Unspecified"}
        if pay.get("min") is not None and pay.get("max") is not None:
            job["salary"] = f"{pay.get('currency', '')} {pay['min']:,} to {pay['max']:,} {(pay.get('interval') or '').replace('-', ' ')}".strip()
        jobs.append(job)
    return jobs


def ashby_jobs(board):
    jobs = []
    for j in _get(f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true").get("jobs", []):
        if j.get("isListed") is False:
            continue
        workplace = (j.get("workplaceType") or ("remote" if j.get("isRemote") else "")).lower().replace("onsite", "on-site")
        jobs.append({"source": "ashby", "board": board, "external_id": str(j.get("id")), "title": j.get("title") or "", "company": board.replace("-", " ").title(),
                     "location": j.get("location") or "", "description": (j.get("descriptionPlain") or "").replace("\x00", ""), "url": j.get("jobUrl") or "",
                     "workplace": workplace, "employment_type": re.sub(r"(?<=[a-z])(?=[A-Z])", "-", j.get("employmentType") or "Unspecified"),
                     "salary": (j.get("compensation") or {}).get("scrapeableCompensationSalarySummary") or "Not listed"})
    return jobs


# Security and IT companies whose public career feeds were checked in December 2026. Used until the setting is filled in; "none" turns it off.
STARTER_BOARDS = {
    "GREENHOUSE_BOARDS": "huntress,okta,expel,sentinellabs,cloudflare,tanium,axonius,vectranetworks,dragos,zscaler,ninjaone",
    "LEVER_SITES": "",
    "ASHBY_BOARDS": "vanta,1password,socket,oneleet,drata",
}


def boards(setting):
    chosen = config.names(setting) or [b for b in STARTER_BOARDS[setting].split(",") if b]
    return [b for b in chosen if b.lower() != "none"]


def configured_feeds():
    """Yield (source, board, jobs or None, error or None). One broken board never stops the others."""
    for source, setting, fetch in (("greenhouse", "GREENHOUSE_BOARDS", greenhouse_jobs), ("lever", "LEVER_SITES", lever_jobs), ("ashby", "ASHBY_BOARDS", ashby_jobs)):
        for board in boards(setting):
            if not SLUG.match(board):
                yield source, board, None, "not a valid board name"
                continue
            try:
                yield source, board, fetch(board), None
            except requests.HTTPError as exc:
                yield source, board, None, "board not found" if exc.response.status_code == 404 else f"HTTP {exc.response.status_code}"
            except Exception as exc:
                yield source, board, None, type(exc).__name__


# ---------- Job sites that offer an open feed ----------
# Each function returns (jobs, problems) for the owner's searches. A failed search never hides the others.

def searches():
    return (config.names("SUPPORT_SEARCHES") or ["help desk", "desktop support", "IT support"],
            config.names("SENIOR_SEARCHES") or ["cybersecurity", "security analyst", "security engineer", "Microsoft Sentinel"])


def home():
    """Where to look for on-site support jobs, or '' when only remote jobs are wanted."""
    if config.flag("PROFILE_REMOTE_ONLY", True):
        return ""
    place = config.text("SEARCH_LOCATION", "Houston, Texas")
    return "" if place.lower() == "none" else place


def plan(search):
    """Every search runs for remote jobs; support searches also run near home."""
    support, senior = searches()
    return [(k, partial(search, k, False)) for k in support + senior] + [(f"{k} near home", partial(search, k, True)) for k in support if home()]


def money(low, high, currency, period):
    if not low and not high:
        return "Not listed"
    amounts = [f"{float(x):,.0f}" if float(x) >= 1000 else f"{float(x):,.2f}" for x in (low, high) if x]
    amounts = list(dict.fromkeys(amounts))
    period = (period or "").lower()
    period = {"hourly": "hour", "annual": "year", "yearly": "year", "monthly": "month"}.get(period, period)
    if currency == "USD":  # "$18.00 - $25.00 per hour" is the form the pay check in scoring reads
        pay = " - ".join(f"${a}" for a in amounts)
    else:
        pay = f"{currency or ''} {' - '.join(amounts)}".strip()
    return f"{pay} per {period}" if period else pay


def reason(exc):
    # Never include the address: some feeds carry the key in it.
    return f"HTTP {exc.response.status_code}" if isinstance(exc, requests.HTTPError) else type(exc).__name__


def gather(source, runs):
    """runs: (label, function returning items). Merges the results and drops repeats."""
    found, problems = {}, []
    for label, run in runs:
        try:
            for job in run():
                found.setdefault(job["external_id"], {"source": source, "board": "", "workplace": "", **job})
        except Exception as exc:
            problems.append(f"{label}: {reason(exc)}")
    return list(found.values()), problems


def dice_call(tool, arguments, waits=(3, 8, None)):
    """Dice's public job search service. It needs no account."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    for wait in waits:
        r = requests.post("https://mcp.dice.com/mcp", json=body, timeout=TIMEOUT, headers={**HEADERS, "Accept": "application/json, text/event-stream"})
        r.raise_for_status()
        text = r.content.decode("utf-8")
        reply = json.loads(next((line[5:] for line in text.split("\n") if line.startswith("data:")), text))
        result = reply.get("result") or {}
        if result.get("content") and not result.get("isError"):
            return json.loads(result["content"][0]["text"])
        if wait is not None:  # it answers "rate limit exceeded" when busy
            time.sleep(wait)
    raise ValueError("Dice did not answer")


def dice_jobs():
    state, failed = home().split(",")[-1].strip().lower(), []

    def full_ad(guid):
        if len(failed) >= 3:  # Dice is busy, so keep the summaries rather than hold up the scan
            return ""
        try:
            return to_text(dice_call("get_job_details", {"job_id": guid}, waits=(None,)).get("description"))
        except Exception:
            failed.append(guid)
            raise

    def search(keyword, local):
        where = {"location": home(), "radius": 35, "radius_unit": "mi"} if local else {"workplace_types": ["Remote"]}
        for j in dice_call("search_jobs", {"keyword": keyword, "jobs_per_page": 50, "posted_date": "SEVEN", **where}).get("data") or []:
            kinds, location = {str(k).lower() for k in j.get("workplaceTypes") or []}, (j.get("jobLocation") or {}).get("displayName") or ("Remote" if "Remote" in (j.get("workplaceTypes") or []) else "")
            guid = str(j.get("guid"))
            yield {"external_id": guid, "title": j.get("title") or "", "company": j.get("companyName") or "Not listed", "location": location,
                   "description": to_text(j.get("summary")), "url": j.get("detailsPageUrl") or "", "employment_type": j.get("employmentType") or "Unspecified",
                   "salary": re.sub(r"^USD ([\d.,]+) - ([\d.,]+) per hour", r"$\1 - $\2 per hour", j.get("salary") or "") or "Not listed",
                   # Many ads tick every box, so a mix is left for the wording of the ad to settle.
                   "workplace": next(iter(kinds)) if len(kinds) == 1 else "hybrid" if kinds and "remote" not in kinds else "",
                   "near": bool(local and state and state in location.lower()),
                   "more": partial(full_ad, guid)}

    return gather("dice", plan(search))


def himalayas_jobs():
    def search(keyword):
        for j in _get("https://himalayas.app/jobs/api/search", q=keyword, country="US").get("jobs") or []:
            yield {"external_id": j.get("guid") or "", "title": j.get("title") or "", "company": j.get("companyName") or "", "location": ", ".join(j.get("locationRestrictions") or []) or "Worldwide",
                   "description": to_text(j.get("description")), "url": j.get("applicationLink") or "", "workplace": "remote", "employment_type": j.get("employmentType") or "Unspecified",
                   "salary": money(j.get("minSalary"), j.get("maxSalary"), j.get("currency"), j.get("salaryPeriod"))}
    return gather("himalayas", [(k, partial(search, k)) for k in sum(searches(), [])])


def jobicy_jobs():
    def search(keyword):
        for j in _get("https://jobicy.com/api/jobs", count=50, geo="usa", tag=keyword).get("jobs") or []:
            yield {"external_id": str(j.get("id")), "title": html.unescape(j.get("jobTitle") or ""), "company": html.unescape(j.get("companyName") or ""), "location": j.get("jobGeo") or "USA",
                   "description": to_text(j.get("jobDescription")), "url": j.get("url") or "", "workplace": "remote", "employment_type": ", ".join(j.get("jobType") or []) or "Unspecified",
                   "salary": money(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency"), j.get("salaryPeriod"))}
    return gather("jobicy", [(k, partial(search, k)) for k in sum(searches(), [])])


def remotive_jobs():
    def latest():  # the open feed is one short list, so one call covers every search
        for j in _get("https://remotive.com/api/remote-jobs").get("jobs") or []:
            yield {"external_id": str(j.get("id")), "title": j.get("title") or "", "company": j.get("company_name") or "", "location": j.get("candidate_required_location") or "Worldwide",
                   "description": to_text(j.get("description")), "url": j.get("url") or "", "workplace": "remote", "employment_type": (j.get("job_type") or "Unspecified").replace("_", " "),
                   "salary": j.get("salary") or "Not listed"}
    return gather("remotive", [("latest jobs", latest)])


def unscramble(text):
    """Remote OK sends some punctuation as UTF-8 bytes read as Latin-1."""
    return re.sub(r"[\xc2-\xf4][\x80-\xbf]{1,3}", lambda m: m[0].encode("latin-1").decode("utf-8", "replace"), text)


def remoteok_jobs():
    def latest():
        for j in _get("https://remoteok.com/api"):
            if j.get("id"):  # the first entry is their legal notice
                yield {"external_id": str(j["id"]), "title": unscramble(html.unescape(j.get("position") or "")), "company": unscramble(html.unescape(j.get("company") or "")), "location": j.get("location") or "Worldwide",
                       "description": to_text(unscramble(j.get("description") or "")), "url": j.get("url") or "", "workplace": "remote",
                       "salary": money(j.get("salary_min"), j.get("salary_max"), "USD", "year")}
    return gather("remoteok", [("latest jobs", latest)])


def weworkremotely_jobs():
    def category(name):
        r = requests.get(f"https://weworkremotely.com/categories/{name}.rss", timeout=TIMEOUT, headers=HEADERS)
        r.raise_for_status()
        if b"<!DOCTYPE" in r.content or b"<!ENTITY" in r.content:
            raise ValueError("unexpected feed")
        for item in ElementTree.fromstring(r.content).iter("item"):
            company, _, title = (item.findtext("title") or "").partition(": ")
            yield {"external_id": item.findtext("guid") or "", "title": title or company, "company": company if title else "Not listed",
                   "location": item.findtext("country") or item.findtext("region") or "Worldwide", "description": to_text(item.findtext("description")),
                   "url": item.findtext("link") or "", "workplace": "remote", "employment_type": item.findtext("type") or "Unspecified"}
    return gather("weworkremotely", [(n, partial(category, n)) for n in ("remote-devops-sysadmin-jobs", "remote-customer-support-jobs", "all-other-remote-jobs")])


def usajobs_jobs():
    headers = {"Host": "data.usajobs.gov", "User-Agent": config.text("USAJOBS_EMAIL"), "Authorization-Key": config.text("USAJOBS_API_KEY")}

    def search(keyword, local):
        where = {"LocationName": home(), "Radius": 35} if local else {"RemoteIndicator": "True"}
        r = requests.get("https://data.usajobs.gov/api/search", timeout=TIMEOUT, headers=headers, params={"Keyword": keyword, "HiringPath": "public;vet", "ResultsPerPage": 100, **where})
        r.raise_for_status()
        for hit in (r.json().get("SearchResult") or {}).get("SearchResultItems") or []:
            j = hit.get("MatchedObjectDescriptor") or {}
            details, pay = (j.get("UserArea") or {}).get("Details") or {}, (j.get("PositionRemuneration") or [{}])[0]
            duties, code = details.get("MajorDuties") or "", pay.get("RateIntervalCode") or ""
            parts = [details.get("JobSummary"), "\n".join(duties) if isinstance(duties, list) else duties, j.get("QualificationSummary")]
            yield {"external_id": str(hit.get("MatchedObjectId")), "title": j.get("PositionTitle") or "", "company": j.get("OrganizationName") or "U.S. Government",
                   "location": j.get("PositionLocationDisplay") or "", "description": "\n\n".join(to_text(p) for p in parts if p), "url": j.get("PositionURI") or "",
                   "workplace": "on-site" if local else "remote", "near": local, "employment_type": ((j.get("PositionSchedule") or [{}])[0]).get("Name") or "Unspecified",
                   "salary": money(pay.get("MinimumRange"), pay.get("MaximumRange"), "USD", {"PA": "year", "Per Year": "year", "PH": "hour", "Per Hour": "hour"}.get(code, code))}

    return gather("usajobs", plan(search))


def adzuna_jobs():
    keys = {"app_id": config.text("ADZUNA_APP_ID"), "app_key": config.text("ADZUNA_APP_KEY")}

    def search(keyword, local):
        where = {"what_phrase": keyword, "where": home(), "distance": 55} if local else {"what": f"remote {keyword}"}  # distance is in kilometres
        for j in _get("https://api.adzuna.com/v1/api/jobs/us/search/1", results_per_page=50, max_days_old=7, sort_by="date", **where, **keys).get("results") or []:
            guessed = str(j.get("salary_is_predicted")) == "1"  # Adzuna's own estimate, not the employer's figure
            yield {"external_id": str(j.get("id")), "title": to_text(j.get("title")), "company": (j.get("company") or {}).get("display_name") or "Not listed",
                   "location": (j.get("location") or {}).get("display_name") or "", "description": to_text(j.get("description")), "url": j.get("redirect_url") or "", "near": local,
                   "employment_type": (j.get("contract_type") or j.get("contract_time") or "Unspecified").replace("_", " "),
                   "salary": "Not listed" if guessed else money(j.get("salary_min"), j.get("salary_max"), "USD", "year")}

    return gather("adzuna", plan(search))


# name: (label, what it covers, home page, hours between checks, settings it needs, function). The gaps respect each site's limits.
SITES = {
    "dice": ("Dice", "Tech jobs, contract and permanent", "https://www.dice.com", 2, (), dice_jobs),
    "usajobs": ("USAJOBS", "Federal government jobs, including those open to veterans", "https://www.usajobs.gov", 3, ("USAJOBS_EMAIL", "USAJOBS_API_KEY"), usajobs_jobs),
    "adzuna": ("Adzuna", "Ads gathered from many job boards and employers", "https://www.adzuna.com", 6, ("ADZUNA_APP_ID", "ADZUNA_APP_KEY"), adzuna_jobs),
    "himalayas": ("Himalayas", "Remote jobs", "https://himalayas.app", 3, (), himalayas_jobs),
    "jobicy": ("Jobicy", "Remote jobs", "https://jobicy.com", 6, (), jobicy_jobs),
    "remotive": ("Remotive", "Remote jobs", "https://remotive.com", 8, (), remotive_jobs),
    "remoteok": ("Remote OK", "Remote jobs", "https://remoteok.com", 4, (), remoteok_jobs),
    "weworkremotely": ("We Work Remotely", "Remote jobs", "https://weworkremotely.com", 4, (), weworkremotely_jobs),
}
LABELS = {name: site[0] for name, site in SITES.items()} | {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "manual": "Added by hand"} | {name: site[0] for name, site in alerts.SITES.items()}


def site_state(name):
    """'on', 'off', or the settings still missing."""
    chosen = [n.lower() for n in config.names("JOB_SITES")]
    if chosen and name not in chosen:
        return "off"
    return ", ".join(s for s in SITES[name][4] if not config.text(s)) or "on"


def search_links():
    """Ready-made searches for sites that do not let other programs read their listings."""
    support, senior = searches()

    def links(keyword, local):
        q, place = quote_plus(keyword), quote_plus(home() if local else "Remote")
        either = quote_plus(f"{keyword} {home()}" if local else f"remote {keyword}")
        return [
            ("Indeed", f"https://www.indeed.com/jobs?q={q}&l={place}&sort=date&fromage=7"),
            ("LinkedIn", f"https://www.linkedin.com/jobs/search/?keywords={q}&location={place if local else 'United+States&f_WT=2'}&f_TPR=r604800&sortBy=DD"),
            ("ZipRecruiter", f"https://www.ziprecruiter.com/jobs-search?search={q}&location={place}&days=10"),
            ("Glassdoor", f"https://www.glassdoor.com/Job/jobs.htm?sc.keyword={either}&fromAge=7"),
            ("Monster", f"https://www.monster.com/jobs/search?q={q}&where={place}"),
            ("CareerBuilder", f"https://www.careerbuilder.com/jobs?keywords={q}&location={place}"),
        ]
    near = [(f"{k}, near {home().split(',')[0]}", links(k, True)) for k in support if home()]
    return near + [(f"{k}, remote", links(k, False)) for k in support + senior]
