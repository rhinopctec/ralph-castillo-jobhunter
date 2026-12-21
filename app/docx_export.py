"""Writes ATS-friendly Word files using only the standard library: one column, real headings, no tables or text boxes."""
import io
import re
import zipfile
from xml.sax.saxutils import escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ACCENT, MUTED = "1F4E79", "555555"
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _run(text, bold=False, italic=False, color=None, size=None):
    props = ("<w:b/>" if bold else "") + ("<w:i/>" if italic else "") + (f'<w:color w:val="{color}"/>' if color else "") + (f'<w:sz w:val="{size}"/>' if size else "")
    out = "<w:tab/>".join(f'<w:t xml:space="preserve">{escape(part)}</w:t>' for part in _ILLEGAL.sub("", text).split("\t"))
    return f"<w:r>{f'<w:rPr>{props}</w:rPr>' if props else ''}{out}</w:r>"


def _p(runs, style=None, extra=""):
    if isinstance(runs, str) and not runs.startswith("<w:r>"):
        runs = _run(runs)
    props = (f'<w:pStyle w:val="{style}"/>' if style else "") + extra
    return f"<w:p>{f'<w:pPr>{props}</w:pPr>' if props else ''}{runs}</w:p>"


def _style(sid, name, ppr="", rpr="", based="Normal"):
    return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/><w:basedOn w:val="{based}"/><w:qFormat/>'
            f"<w:pPr>{ppr}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>")


STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr>
<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri" w:eastAsia="Calibri"/><w:sz w:val="22"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:pPr><w:spacing w:before="0" w:after="60" w:line="252" w:lineRule="auto"/></w:pPr></w:style>
{_style("Title", "Title", '<w:spacing w:before="0" w:after="0"/><w:jc w:val="center"/>', '<w:b/><w:sz w:val="40"/>')}
{_style("Contact", "Contact", '<w:spacing w:before="0" w:after="20"/><w:jc w:val="center"/>', '<w:sz w:val="20"/>')}
{_style("Heading1", "heading 1", f'<w:keepNext/><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="{ACCENT}"/></w:pBdr><w:spacing w:before="180" w:after="80"/><w:outlineLvl w:val="0"/>', f'<w:b/><w:color w:val="{ACCENT}"/><w:sz w:val="24"/>')}
{_style("Heading2", "heading 2", '<w:keepNext/><w:tabs><w:tab w:val="right" w:pos="10080"/></w:tabs><w:spacing w:before="100" w:after="20"/><w:outlineLvl w:val="1"/>', '')}
{_style("Bullet", "List Bullet", '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr><w:spacing w:before="0" w:after="30"/>')}
</w:styles>"""
NUMBERING = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering xmlns:w="{W}"><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="360" w:hanging="220"/></w:pPr></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>"""
TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/><Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>"""
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RELS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{_REL}/officeDocument" Target="word/document.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>"""
DOC_RELS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{_REL}/styles" Target="styles.xml"/><Relationship Id="rId2" Type="{_REL}/numbering" Target="numbering.xml"/></Relationships>"""


def _package(paragraphs, title, author):
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W}"><w:body>{"".join(paragraphs)}'
                '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1008" w:right="1080" w:bottom="1008" w:left="1080" w:header="500" w:footer="500" w:gutter="0"/></w:sectPr></w:body></w:document>')
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title>{escape(_ILLEGAL.sub('', title))}</dc:title><dc:creator>{escape(author)}</dc:creator></cp:coreProperties>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in (("[Content_Types].xml", TYPES), ("_rels/.rels", RELS), ("word/document.xml", document), ("word/_rels/document.xml.rels", DOC_RELS),
                           ("word/styles.xml", STYLES), ("word/numbering.xml", NUMBERING), ("docProps/core.xml", core)):
            z.writestr(name, body)
    return buffer.getvalue()


def _bare(url):
    return re.sub(r"^https?://(www\.)?", "", url or "").rstrip("/")


def _header(r):
    c = r["contact"]
    line = " | ".join(x for x in (c.get("location"), c.get("phone"), c.get("email"), _bare(c.get("website")), _bare(c.get("linkedin"))) if x)
    return [_p(_run(r["name"]), "Title"), _p(_run(r["headline"], bold=True, color=ACCENT, size=23), "Contact"), _p(_run(line), "Contact")]


def _role(role):
    out = [_p(_run(role["title"], bold=True) + _run(f", {role['company']}") + _run(f"\t{role['dates']}", color=MUTED), "Heading2")]
    if role.get("note"):
        out.append(_p(_run(role["note"], italic=True, color=MUTED, size=20), extra='<w:keepNext/><w:spacing w:before="0" w:after="30"/>'))
    return out + [_p(_run(b), "Bullet") for b in role["bullets"]]


def resume_docx(r):
    out = _header(r)
    if r["tagline"]:
        out.append(_p(_run(r["tagline"], italic=True, color=MUTED), "Contact"))
    out += [_p("Professional Summary", "Heading1"), _p(_run(r["summary"])), _p(r["skills_heading"], "Heading1")]
    out += [_p(_run(f"{label}: ", bold=True) + _run(items)) for label, items in r["skills"]]
    out.append(_p("Professional Experience", "Heading1"))
    for role in r["roles"]:
        out += _role(role)
    out.append(_p("Military Service", "Heading1"))
    out += _role(r["military"])
    out.append(_p("Certifications", "Heading1"))
    out += [_p(_run(c), "Bullet") for c in r["certifications"]]
    if r["in_progress"]:
        out.append(_p(_run("In progress: " + ", ".join(r["in_progress"])), "Bullet"))
    out.append(_p("Continuing Education", "Heading1"))
    out += [_p(_run(e), "Bullet") for e in r["education"]]
    return _package(out, f"{r['name']} Resume", r["name"])


def cover_letter_docx(r, text):
    out = _header(r) + [_p("")]
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = block.split("\n")
        out += [_p(_run(line), extra=f'<w:spacing w:before="0" w:after="{160 if i == len(lines) - 1 else 0}"/>') for i, line in enumerate(lines)]
    return _package(out, f"{r['name']} Cover Letter", r["name"])
