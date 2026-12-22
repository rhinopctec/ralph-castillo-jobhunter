"""Reads the job alert emails that Indeed, LinkedIn and ZipRecruiter send to a mailbox the owner chose.

It opens mail from those senders only, never changes the mailbox, and never visits the sites. Email text is untrusted:
links are kept only when they are https and lead to the sender's own site."""
import email
import hashlib
import imaplib
import re
import ssl
from datetime import datetime, timedelta, timezone
from email import policy
from email.utils import parseaddr
from html.parser import HTMLParser
from urllib.parse import urlsplit

SITES = {  # source: (label, domain, job number in a link, clean link, other links that can lead to a job)
    "indeed_alert": ("Indeed alerts", "indeed.com", re.compile(r"[?&]v?jk(?:=|%3D)([0-9a-f]{16})\b", re.I), "https://www.indeed.com/viewjob?jk={}", re.compile(r"^https://cts\.|/(?:rc|pagead)/clk|/viewjob", re.I)),
    "linkedin_alert": ("LinkedIn alerts", "linkedin.com", re.compile(r"(?:/jobs/view/(?:[^/?#]*-)?|[?&]currentJobId=)(\d{6,})"), "https://www.linkedin.com/jobs/view/{}/", None),
    "ziprecruiter_alert": ("ZipRecruiter alerts", "ziprecruiter.com", None, "", re.compile(r"/(?:e?km|k|c|jobs?|clk|job-redirect)/|[?&](?:jid|lvk)=", re.I)),
}
FIRST_LOOK, MAX_MESSAGES, MAX_BYTES, TIMEOUT = timedelta(days=14), 100, 2_000_000, 20
HOST = re.compile(r"^(?=.{4,253}$)[a-z0-9-]+(?:\.[a-z0-9-]+)+$", re.I)
ADDRESS = re.compile(r'^[^\s@"\\(){}%*]{1,64}@[a-z0-9.-]{3,250}$', re.I)
# Mail about applications already sent, not new jobs.
OTHER_MAIL = re.compile(r"\byour application\b|\bindeed application\b|\bapplication (?:was |has been )?(?:sent|submitted|viewed|received)\b", re.I)
BLOCKS = {"p", "div", "br", "tr", "td", "th", "table", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "hr"}
# Button and footer text, which is never a job title, company or place.
NOISE = re.compile(r"^(?:(?:see|view|browse|search|edit|manage|unsubscribe|apply|easily apply|easy apply|1-click|quick apply)\b.*|save (?:this )?job|get (?:the|new|job|more)\b.*|(?:learn|read|show) (?:more|all)\b.*|click here.*"
                   r"|new|promoted|sponsored|featured|urgently hiring|hiring multiple.*|actively (?:recruiting|hiring)|responsive employer|be (?:an early applicant|among the first).*|(?:your )?job alerts?\b.*"
                   r"|\W*\d+(?:\.\d+)?\W*|(?:just |active )?(?:posted|now|today|yesterday)|(?:posted |active )?\d+\+? ?(?:m|h|d|w|minutes?|hours?|days?|weeks?|months?)(?: ago)?|\d+ (?:applicants?|connections?|school alum\w*).*|.*\bjobs? (?:in|near|for)\b.*|.*\bjobs)$", re.I)
PLACE = re.compile(r"\b(?:remote|hybrid|on-?site|anywhere|united states|work from home)\b|, [a-z]{2}(?: \d{5})?$", re.I)
PAY = re.compile(r"\$\s?\d")
FOOTER = re.compile(r"unsubscribe|privacy policy|this (?:email|message) was (?:sent|intended)|©|you are receiving", re.I)


class MailboxError(Exception):
    """A problem the owner can act on. The text never contains the password."""


class _Lines(HTMLParser):
    """Turns an email into its visible lines, each with the link it sits in."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.text, self.link, self.hidden = [], "", "", 0

    def flush(self):
        words = " ".join(re.sub(r"[\u200b-\u200f\u00ad\u034f\ufeff\x00]", "", self.text).split())
        if words:
            self.lines.append((words[:600], self.link))
        self.text = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "title"):
            self.hidden += 1
        elif tag == "a":
            self.flush()
            self.link = (dict(attrs).get("href") or "").strip()
        elif tag in BLOCKS:
            self.flush()

    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self.hidden = max(0, self.hidden - 1)
        elif tag == "a":
            self.flush()
            self.link = ""
        elif tag in BLOCKS:
            self.flush()

    def handle_data(self, data):
        if not self.hidden:
            self.text += data


def _belongs(host, domain):
    host = (host or "").lower()
    return host == domain or host.endswith("." + domain)


def job_link(source, link):
    """(job number or '', safe link), or None when the link does not lead to a job on the sender's own site."""
    _, domain, number, clean, other = SITES[source]
    try:
        parts = urlsplit(link)
        if parts.scheme != "https" or not _belongs(parts.hostname, domain) or parts.username or len(link) > 4000:
            return None
    except ValueError:
        return None
    found = number and number.search(link)
    if found:
        return found[1].lower(), clean.format(found[1].lower())
    return ("", link) if other and other.search(link) else None


def parse_jobs(source, markup):
    """The jobs in one alert email. Each starts at a linked title, followed by the company, the place and maybe the pay."""
    reader = _Lines()
    reader.feed(markup)
    reader.close()
    reader.flush()
    cards = []
    for words, link in reader.lines:
        if cards and FOOTER.search(words):
            break
        job, card = job_link(source, link), cards[-1] if cards else None
        if NOISE.match(words):
            continue
        same = card and job and (job[1] == card["url"] or (job[0] and job[0] == card["number"]))
        if job and not same and not (card and not job[0] and not card["rest"]):  # a second link right after a title is the company's name
            cards.append({"number": job[0], "url": job[1], "title": words, "rest": []})
        elif card and words != card["title"] and len(card["rest"]) < 12:
            card["rest"] += [w for w in (x.strip(" ·•|") for x in re.split(r"\s+[·•|]\s+", words)) if w and not NOISE.match(w)]
    jobs = {}
    for card in cards:
        rest = list(card["rest"])
        pay = next((w for w in rest if PAY.search(w) and len(w) < 90), "")
        rest = [w for w in rest if w != pay]
        if not rest:
            continue
        company, rest = re.sub(r"\s+\d\.\d(?:\s*★)?$", "", rest[0]), rest[1:]
        place = next((w for w in rest if len(w) < 120 and PLACE.search(w)), "")
        if not place and " - " in company and PLACE.search(company.rsplit(" - ", 1)[1]):
            company, place = company.rsplit(" - ", 1)
        if len(company) > 120 or not (place or PLACE.search(card["title"])):
            continue
        number = card["number"] or hashlib.sha256(f"{card['title']}|{company}|{place}".lower().encode()).hexdigest()[:32]
        jobs.setdefault(number, {"source": source, "board": "", "external_id": number, "title": card["title"][:300], "company": company, "location": place, "url": card["url"],
                                 "description": "\n".join(w for w in rest if w != place), "workplace": "", "salary": pay or "Not listed"})
    return list(jobs.values())


def _sender(header):
    """The alert source for an email, judged by its From and Subject lines, or None."""
    message = email.message_from_bytes(header, policy=policy.default)
    try:
        address, subject = parseaddr(str(message["From"] or ""))[1], str(message["Subject"] or "")
    except Exception:  # a badly formed header
        return None
    if OTHER_MAIL.search(subject):
        return None
    domain = address.rpartition("@")[2]
    return next((source for source, site in SITES.items() if _belongs(domain, site[1])), None)


def _html(raw):
    part = email.message_from_bytes(raw, policy=policy.default).get_body(("html",))
    if part is None:
        return ""
    try:
        return part.get_content()
    except LookupError:  # an unknown character set
        return part.get_payload(decode=True).decode("utf-8", "replace")


class Mailbox:
    """A read-only connection to the inbox. Use it in a with block."""

    def __init__(self, host, user, password):
        self.host, self.user, self.password, self.imap = host, user, password, None

    def __enter__(self):
        if not HOST.match(self.host) or not ADDRESS.match(self.user):
            raise MailboxError("The mail server or address is not valid.")
        try:
            self.imap = imaplib.IMAP4_SSL(self.host, 993, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailboxError(f"Could not reach the mail server ({type(exc).__name__}).") from None
        try:
            self.imap.login(self.user, self.password)
        except (imaplib.IMAP4.error, UnicodeError, OSError):
            self.__exit__()
            raise MailboxError("The mail server did not accept the address or password.") from None
        try:
            self._ok(self.imap.select("INBOX", readonly=True))
        except (imaplib.IMAP4.error, OSError):
            self.__exit__()
            raise MailboxError("The inbox could not be opened.") from None
        self.validity = (self.imap.response("UIDVALIDITY")[1] or [b""])[0] or b""
        return self

    def __exit__(self, *_):
        try:
            self.imap.logout()
        except (imaplib.IMAP4.error, OSError):
            pass

    @staticmethod
    def _ok(reply):
        if reply[0] != "OK":
            raise imaplib.IMAP4.error("refused")
        return reply[1]

    def _fetch(self, uid, what):
        return next((part[1] for part in self._ok(self.imap.uid("FETCH", str(uid), what)) if isinstance(part, tuple)), b"")

    def new_alerts(self, seen):
        """({source: [html of each alert]}, what to pass as seen next time). seen: {'validity', 'uid'} from the last look."""
        validity = self.validity.decode("ascii", "replace")
        last = int(seen.get("uid", 0)) if seen.get("validity") == validity else 0
        try:
            query = ("UID", f"{last + 1}:*") if last else ("SINCE", (datetime.now(timezone.utc) - FIRST_LOOK).strftime("%d-%b-%Y"))
            found = b" ".join(x for x in self._ok(self.imap.uid("SEARCH", *query)) if x)
            uids = sorted(int(u) for u in found.split() if int(u) > last)[:MAX_MESSAGES]
            mail = {}
            for uid in uids:
                source = _sender(self._fetch(uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])"))
                if source:
                    mail.setdefault(source, []).append(_html(self._fetch(uid, f"(BODY.PEEK[]<0.{MAX_BYTES}>)")))
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailboxError(f"Reading the mailbox failed ({type(exc).__name__}).") from None
        return mail, {"validity": validity, "uid": uids[-1] if uids else last}
