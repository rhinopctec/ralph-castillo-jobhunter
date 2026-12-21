"""Recovery commands, for whoever controls the server:
docker compose exec web python -m app.admin reset-password
docker compose exec web python -m app.admin disable-mfa"""
import getpass
import sys

from .db import SessionLocal
from .models import User
from .security import MIN_PASSWORD, audit, end_sessions, hasher


def main():
    command = sys.argv[1] if len(sys.argv) == 2 else ""
    if command not in ("reset-password", "disable-mfa"):
        sys.exit(__doc__)
    with SessionLocal() as db:
        user = db.get(User, 1)
        if not user:
            sys.exit("No account exists yet. Open the app to create it.")
        if command == "reset-password":
            password = getpass.getpass("New password: ")
            if len(password) < MIN_PASSWORD or password != getpass.getpass("Again: "):
                sys.exit(f"Passwords must match and have at least {MIN_PASSWORD} characters.")
            user.password_hash = hasher.hash(password)
        else:
            user.totp_enabled, user.totp_secret = False, ""
        db.commit()
        end_sessions(db, user.id)
        audit(db, f"admin_{command.replace('-', '_')}")
    print("Done. All sessions were signed out.")


if __name__ == "__main__":
    main()
