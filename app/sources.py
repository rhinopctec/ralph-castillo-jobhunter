"""Public job-board feeds. Nothing here touches Indeed or LinkedIn."""
import html
import re

import requests

from . import config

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


def _get(url):
    r = requests.get(url, timeout=TIMEOUT, headers=HEADERS)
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


def configured_feeds():
    """Yield (source, board, jobs or None, error or None). One broken board never stops the others."""
    for source, setting, fetch in (("greenhouse", "GREENHOUSE_BOARDS", greenhouse_jobs), ("lever", "LEVER_SITES", lever_jobs)):
        for board in config.names(setting):
            if not SLUG.match(board):
                yield source, board, None, "not a valid board name"
                continue
            try:
                yield source, board, fetch(board), None
            except requests.HTTPError as exc:
                yield source, board, None, "board not found" if exc.response.status_code == 404 else f"HTTP {exc.response.status_code}"
            except Exception as exc:
                yield source, board, None, type(exc).__name__
