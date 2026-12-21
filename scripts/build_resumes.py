"""Rebuild the two base resumes from candidate/facts.json. Needs only Python's standard library."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.docx_export import resume_docx  # noqa: E402
from app.facts import TRACKS, build_resume, load_default_facts  # noqa: E402

facts = load_default_facts()
for track in TRACKS:
    target = ROOT / "candidate" / f"{facts['tracks'][track]['file_name']}.docx"
    target.write_bytes(resume_docx(build_resume(facts, track)))
    print(target.name)
