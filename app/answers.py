"""The answer sheet: what application forms ask again and again. Your own answers live in the database, never in the code."""
import re

from .models import Setting

MAX_LENGTH = 30_000
QUESTIONS = """Are you authorized to work in the United States?

Will you now or in the future need visa sponsorship?

Will you agree to a background check and drug test?

Expected pay, IT support

Expected pay, cybersecurity

Earliest start date

Shifts you can work

Employment types you accept

Willing to travel?

Internet speed at home, and wired or wireless

Years of experience with Microsoft 365

Years of experience with Active Directory

Years of experience with PowerShell

Years of experience with Microsoft Sentinel

Reason for leaving your current job"""


def load(db):
    saved = db.get(Setting, "answers")
    return saved.value if saved else QUESTIONS


def parse(text):
    """[(question, answer)]: the first line of each block is the question, the lines under it are the answer."""
    blocks = [[line.strip() for line in block.split("\n") if line.strip()] for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n"))]
    return [(b[0], "\n".join(b[1:])) for b in blocks if b]


def from_resume(facts):
    """[(heading, [(label, value)])] for the parts of a form that ask for the resume again."""
    contact = facts["contact"]
    labels = {"email": "Email", "phone": "Phone", "location": "Location", "website": "Website", "linkedin": "LinkedIn"}
    certifications = dict.fromkeys(facts["certifications"]["senior"] + facts["certifications"]["support"])
    return [("Contact", [("Name", facts["name"])] + [(labels.get(k, k.title()), v) for k, v in contact.items() if v]),
            ("Work history", [(r["dates"], f"{r['title']}, {r['company']}") for r in facts["experience"]] + [(facts["military"]["dates"], f"{facts['military']['title']}, {facts['military']['company']}")]),
            ("Education", [("School and subject", e) for e in facts["education"]]),
            ("Certifications", [("Completed", c) for c in certifications] + [("In progress", c) for c in facts["in_progress"]])]
