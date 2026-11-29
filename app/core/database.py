from urllib.parse import urlparse
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker, declarative_base
from sqlalchemy.pool import NullPool

from app.core.config import DATABASE_URL, IS_VERCEL


DEBT_MIGRATION_COLUMNS = [
    ("principal_amount", "DOUBLE PRECISION", "FLOAT"),
    ("has_interest", "BOOLEAN DEFAULT FALSE", "BOOLEAN DEFAULT 0"),
    ("interest_period", "TEXT", "VARCHAR"),
    ("interest_type", "TEXT", "VARCHAR"),
]


def _build_engine():
    is_sqlite = DATABASE_URL.startswith("sqlite")
    if is_sqlite:
        return create_engine(
            DATABASE_URL,
            connect_args={"check_same_thread": False},
        )

    # PostgreSQL (Supabase)
    connect_args = {}
    parsed = urlparse(DATABASE_URL)
    hostname = (parsed.hostname or "").lower()
    is_local = hostname in ("localhost", "127.0.0.1", "::1")
    if not is_local and "sslmode=" not in (parsed.query or "").lower():
        connect_args["sslmode"] = "require"

    engine_kwargs = {
        "connect_args": connect_args,
    }

    if IS_VERCEL:
        # Serverless + Supabase PgBouncer Transaction Pooler: evita conexoes ociosas presas
        engine_kwargs["poolclass"] = NullPool
    else:
        engine_kwargs["pool_pre_ping"] = True
        engine_kwargs["pool_recycle"] = 300

    return create_engine(DATABASE_URL, **engine_kwargs)


engine = _build_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

_migrated_engines: set[int] = set()


def ensure_schema_migrations(target_engine=None) -> None:
    """Garante colunas novas na tabela debts em bancos SQLite ou PostgreSQL ja existentes."""
    eng = target_engine or engine
    eng_id = id(eng)
    if eng_id in _migrated_engines:
        return

    inspector = inspect(eng)
    if not inspector.has_table("debts"):
        return

    existing_cols = {col["name"] for col in inspector.get_columns("debts")}
    missing = [col for col in DEBT_MIGRATION_COLUMNS if col[0] not in existing_cols]
    if missing:
        is_sqlite = eng.dialect.name == "sqlite"
        with eng.begin() as conn:
            for col_name, pg_type, sqlite_type in missing:
                if is_sqlite:
                    conn.execute(text(f"ALTER TABLE debts ADD COLUMN {col_name} {sqlite_type}"))
                else:
                    conn.execute(text(f"ALTER TABLE debts ADD COLUMN IF NOT EXISTS {col_name} {pg_type}"))

    _migrated_engines.add(eng_id)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
