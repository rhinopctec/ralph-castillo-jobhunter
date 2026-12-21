"""Settings, read from the environment on each call so tests and restarts always see current values."""
import os


def text(name, default=""):
    return (os.getenv(name) or default).strip()


def integer(name, default, low=0, high=10**6):
    try:
        return max(low, min(high, int(text(name, str(default)))))
    except ValueError:
        return default


def flag(name, default=False):
    return text(name, str(default)).lower() in ("1", "true", "yes", "on")


def names(name):
    return [x.strip() for x in text(name).split(",") if x.strip()]


def app_secret():
    secret = text("APP_SECRET")
    if len(secret) < 32:
        raise RuntimeError("APP_SECRET must be set to at least 32 random characters. Run ./setup.sh to create .env.")
    return secret
