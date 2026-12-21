import os

from sqlalchemy import URL, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker


def database_url():
    if os.getenv("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    # Built from parts so that a password may contain characters such as @ or /.
    return URL.create("postgresql+psycopg", username=os.getenv("DB_USER", "jobhunter"), password=os.getenv("POSTGRES_PASSWORD"),
                      host=os.getenv("DB_HOST", "db"), port=5432, database=os.getenv("DB_NAME", "jobhunter"))


engine = create_engine(database_url(), pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema():
    """Create missing tables, and add columns that an older version of the app did not have."""
    from . import models  # noqa: F401
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(7261001)"))
        Base.metadata.create_all(conn)
        quote = conn.dialect.identifier_preparer.quote
        for table in Base.metadata.sorted_tables:
            existing = {c["name"] for c in inspect(conn).get_columns(table.name)}
            for column in table.columns:
                if column.name in existing:
                    continue
                conn.execute(text(f"ALTER TABLE {quote(table.name)} ADD COLUMN {quote(column.name)} {column.type.compile(conn.dialect)}"))
                if column.default is not None and column.default.is_scalar:
                    conn.execute(table.update().values({column.name: column.default.arg}))


if __name__ == "__main__":
    ensure_schema()
    print("Database is ready.")
