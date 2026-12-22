"""PDF copies of the resume and cover letter, laid out like the Word files: one column, real text, no tables."""
import io
import re
import unicodedata
from xml.sax.saxutils import escape

from reportlab.lib.enums import TA_CENTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import CondPageBreak, Flowable, HRFlowable, Paragraph, SimpleDocTemplate, Spacer

from .docx_export import ACCENT, MUTED, _bare

BASE = ParagraphStyle("base", fontName="Helvetica", fontSize=10, leading=13, spaceAfter=3)
CENTER = ParagraphStyle("center", BASE, alignment=TA_CENTER, spaceAfter=1)
CONTACT = ParagraphStyle("contact", CENTER, fontSize=9)
NAME = ParagraphStyle("name", CENTER, fontName="Helvetica-Bold", fontSize=19, leading=23)
HEADING = ParagraphStyle("heading", BASE, fontName="Helvetica-Bold", fontSize=11.5, leading=14, textColor="#" + ACCENT, spaceBefore=8, spaceAfter=1, keepWithNext=1)
BULLET = ParagraphStyle("bullet", BASE, leftIndent=16, bulletIndent=5, spaceAfter=1.5)
LETTER = ParagraphStyle("letter", BASE, fontSize=10.5, leading=14.5, spaceAfter=0)


CLOSEST = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2212": "-", "\u2192": "to", "\u0141": "L", "\u0142": "l", "\u0110": "D", "\u0111": "d", "\u0131": "i"})


def _t(text):
    """Text the built-in fonts can show. Accents stay; anything they lack becomes its closest plain letter."""
    out = []
    for ch in text.replace("\t", " ").translate(CLOSEST):
        try:
            ch.encode("cp1252")
        except UnicodeEncodeError:
            ch = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode()
        out.append(ch if ch.isprintable() else "")
    return escape("".join(out))


class _RoleLine(Flowable):
    """Title and company on the left, dates on the right."""

    def __init__(self, role):
        super().__init__()
        self.left = Paragraph(f"<b>{_t(role['title'])}</b>, {_t(role['company'])}", BASE)
        self.right, self.keepWithNext = _t(role["dates"]).replace("&amp;", "&"), 1

    def wrap(self, width, height):
        self.width = width
        self.height = self.left.wrap(width - 95, height)[1]
        return width, self.height

    def getSpaceBefore(self):
        return 5

    def getSpaceAfter(self):
        return 1

    def draw(self):
        self.left.drawOn(self.canv, 0, 0)
        self.canv.setFont("Helvetica", 10)
        self.canv.setFillColor("#" + MUTED)
        self.canv.drawRightString(self.width, self.height - 10, self.right)


def _build(story, title, author):
    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=(612, 792), leftMargin=54, rightMargin=54, topMargin=48, bottomMargin=48, title=title, author=author).build(story)
    return buffer.getvalue()


def _header(r):
    c = r["contact"]
    line = " | ".join(x for x in (c.get("location"), c.get("phone"), c.get("email"), _bare(c.get("website")), _bare(c.get("linkedin"))) if x)
    return [Paragraph(_t(r["name"]), NAME), Paragraph(f'<font color="#{ACCENT}"><b>{_t(r["headline"])}</b></font>', CENTER), Paragraph(_t(line), CONTACT)]


def _heading(text):
    return [CondPageBreak(60), Paragraph(_t(text), HEADING), HRFlowable(width="100%", thickness=0.8, color="#" + ACCENT, spaceBefore=0, spaceAfter=4)]


def _bullets(items):
    return [Paragraph(_t(x), BULLET, bulletText="\u2022") for x in items]


def _role(role):
    out = [CondPageBreak(45), _RoleLine(role)]
    if role.get("note"):
        out.append(Paragraph(f'<font color="#{MUTED}"><i>{_t(role["note"])}</i></font>', BASE))
    return out + _bullets(role["bullets"])


def resume_pdf(r):
    story = _header(r)
    if r["tagline"]:
        story.append(Paragraph(f'<font color="#{MUTED}"><i>{_t(r["tagline"])}</i></font>', CENTER))
    story += _heading("Professional Summary") + [Paragraph(_t(r["summary"]), BASE)] + _heading(r["skills_heading"])
    story += [Paragraph(f"<b>{_t(label)}:</b> {_t(items)}", BASE) for label, items in r["skills"]]
    story += _heading("Professional Experience")
    for role in r["roles"]:
        story += _role(role)
    story += _heading("Military Service") + _role(r["military"])
    story += _heading("Certifications") + _bullets(r["certifications"] + (["In progress: " + ", ".join(r["in_progress"])] if r["in_progress"] else []))
    story += _heading("Continuing Education") + _bullets(r["education"])
    return _build(story, f"{r['name']} Resume", r["name"])


def cover_letter_pdf(r, text):
    story = _header(r) + [Spacer(1, 16)]
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        story += [Paragraph("<br/>".join(_t(line) for line in block.split("\n")), LETTER), Spacer(1, 9)]
    return _build(story, f"{r['name']} Cover Letter", r["name"])
