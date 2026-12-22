import os
import re

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/postgres")
os.environ.update(APP_SECRET="t" * 40, SETUP_CODE="setup-code-1", SITE_HOST="localhost", SITE_URL="https://localhost", LOCAL_AREAS="Houston")
os.environ.update(JOB_SITES="none", GREENHOUSE_BOARDS="none", LEVER_SITES="none", ASHBY_BOARDS="none")  # tests never touch the network
for name in ("ANTHROPIC_API_KEY", "SMTP_HOST", "MAIL_FROM"):
    os.environ.pop(name, None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db as database  # noqa: E402
from app import tasks  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Application, Job  # noqa: E402

PASSWORD = "correct horse battery"


class Browser(TestClient):
    """A client that behaves like a browser: sends Origin, and picks up the CSRF token from the page."""

    def __init__(self, **kwargs):
        super().__init__(app, base_url="https://localhost", headers={"origin": "https://localhost"}, **kwargs)

    def submit(self, url, /, page="/settings", **data):
        found = re.search(r'name="csrf" value="([^"]+)"', self.get(page).text)
        return self.post(url, data={"csrf": found.group(1) if found else "", **data})


@pytest.fixture
def db():
    database.Base.metadata.drop_all(database.engine)
    database.ensure_schema()
    with database.SessionLocal() as session:
        yield session


@pytest.fixture
def anon(db):
    return Browser()


@pytest.fixture
def web(anon):
    r = anon.post("/setup", data={"code": "setup-code-1", "username": "ralph", "password": PASSWORD, "again": PASSWORD})
    assert r.status_code == 200 and "Dashboard" in r.text
    return anon


@pytest.fixture
def queued(monkeypatch):
    calls = []
    for task in (tasks.scan_jobs, tasks.tailor_application):
        monkeypatch.setattr(task, "apply_async", lambda args=(), _name=task.name, **kw: calls.append((_name, args)))
    return calls


@pytest.fixture
def make_app(web, db):
    """An approved application on a Greenhouse job, unless told otherwise."""
    def build(approve=True, **fields):
        job = Job(**{"source": "greenhouse", "board": "acme", "external_id": "42", "title": "Help Desk Technician", "company": "Acme", "url": "https://example.com/42", "track": "support", "description": "Tier 1 help desk", **fields})
        db.add(job)
        db.commit()
        web.submit(f"/job/{job.id}/prepare")
        record = db.query(Application).filter_by(job_id=job.id).one()
        if approve:
            web.submit(f"/application/{record.id}/save", action="approve", summary=record.tailored_resume, cover=record.cover_letter)
        db.refresh(record)
        return record
    return build
