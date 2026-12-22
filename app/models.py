from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def now_utc():
    return datetime.now(timezone.utc)


Stamp = DateTime(timezone=True)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(40), default="manual")
    board: Mapped[str] = mapped_column(String(100), default="")
    external_id: Mapped[str] = mapped_column(String(300), default="")
    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str] = mapped_column(String(300), default="Unknown")
    location: Mapped[str] = mapped_column(String(300), default="")
    remote: Mapped[bool] = mapped_column(Boolean, default=False)
    employment_type: Mapped[str] = mapped_column(String(100), default="Unspecified")
    salary: Mapped[str] = mapped_column(String(200), default="Not listed")
    description: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(Text, unique=True)
    score: Mapped[int] = mapped_column(Integer, default=0)
    track: Mapped[str] = mapped_column(String(20), default="senior")
    status: Mapped[str] = mapped_column(String(40), default="new")  # new, reviewed, applying, dismissed
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)
    notified: Mapped[bool] = mapped_column(Boolean, default=False)
    pasted: Mapped[bool] = mapped_column(Boolean, default=False)  # the description is a pasted page that AI has not read yet
    listed: Mapped[bool] = mapped_column(Boolean, default=False)  # already in a morning list
    discovered_at: Mapped[datetime] = mapped_column(Stamp, default=now_utc)
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_source_external"),)


class Application(Base):
    __tablename__ = "applications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(Integer, unique=True)
    # draft, approved, submitting, unconfirmed, submitted, interviewing, offer, rejected, withdrawn
    status: Mapped[str] = mapped_column(String(40), default="draft")
    track: Mapped[str] = mapped_column(String(20), default="senior")
    tailored_resume: Mapped[str] = mapped_column(Text, default="")  # the summary paragraph
    bullet_ids: Mapped[str] = mapped_column(Text, default="")  # comma-separated ids; empty means all
    rewrites: Mapped[str] = mapped_column(Text, default="")  # JSON {bullet id: {"from", "to", "use"}}
    cover_letter: Mapped[str] = mapped_column(Text, default="")
    answers: Mapped[str] = mapped_column(Text, default="")
    ai_status: Mapped[str] = mapped_column(String(20), default="")  # queued, done, error, not_remote
    ai_notes: Mapped[str] = mapped_column(Text, default="")
    user_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    approved_hash: Mapped[str] = mapped_column(String(64), default="")
    submission_method: Mapped[str] = mapped_column(String(80), default="")
    submission_ref: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(Stamp, default=now_utc)
    submitted_at: Mapped[datetime | None] = mapped_column(Stamp, nullable=True)
    followed_up_at: Mapped[datetime | None] = mapped_column(Stamp, nullable=True)
    responded_at: Mapped[datetime | None] = mapped_column(Stamp, nullable=True)
    interviewed_at: Mapped[datetime | None] = mapped_column(Stamp, nullable=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)  # always 1: this is a single-owner app
    username: Mapped[str] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    totp_secret: Mapped[str] = mapped_column(Text, default="")  # encrypted
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_last_step: Mapped[int] = mapped_column(Integer, default=0)


class UserSession(Base):
    __tablename__ = "user_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    csrf: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(Stamp, default=now_utc)
    last_seen: Mapped[datetime] = mapped_column(Stamp, default=now_utc)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(Stamp, default=now_utc, index=True)
    action: Mapped[str] = mapped_column(String(60), index=True)
    ip: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[str] = mapped_column(Text, default="")


class ScanRun(Base):
    __tablename__ = "scan_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(Stamp, default=now_utc)
    finished_at: Mapped[datetime | None] = mapped_column(Stamp, nullable=True)
    found: Mapped[int] = mapped_column(Integer, default=0)
    added: Mapped[int] = mapped_column(Integer, default=0)
    filtered: Mapped[int] = mapped_column(Integer, default=0)
    known: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[str] = mapped_column(Text, default="")


class EmployerAuthorization(Base):
    """An API key that an employer issued so this app may submit to their job board."""
    __tablename__ = "employer_authorizations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(20))
    board: Mapped[str] = mapped_column(String(100))
    api_key: Mapped[str] = mapped_column(Text)  # encrypted
    permission_note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(Stamp, default=now_utc)
    __table_args__ = (UniqueConstraint("provider", "board", name="uq_provider_board"),)
