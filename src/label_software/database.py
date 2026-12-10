import logging
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, DeclarativeBase

logger = logging.getLogger(__name__)

engine = None
SessionLocal = None


class Base(DeclarativeBase):
    pass


def init_db(database_url: str):
    global engine, SessionLocal
    # Pool sizing matters here. `frame-info` is polled by the client while a proxy builds, and
    # FastAPI runs sync endpoints on a 40-thread pool, so a single heavy video can have dozens of
    # requests in flight at once. With SQLAlchemy's default pool (5 + 10 overflow) those requests
    # exhaust the pool, every later request times out after 30 s, and the server stays wedged long
    # after the video finishes — observed twice on 2026-09-23, both times taking the whole tool down.
    # SQLite connections to a local file are cheap, so the pool is sized to the thread pool instead.
    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False, "timeout": 30},
        pool_size=40,
        max_overflow=20,
        pool_timeout=10,      # fail a request fast rather than occupying a thread for 30 s
        pool_recycle=1800,
        pool_pre_ping=True,   # drop dead connections instead of handing them out
    )
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    from . import models  # noqa: F401  (registers tables on Base.metadata)
    Base.metadata.create_all(bind=engine)
    _add_missing_columns(engine)
    _relax_temporal_not_null(engine, database_url)


def _add_missing_columns(eng):
    """Add columns that create_all won't add to existing tables."""
    migrations = [
        ("videos", "source_type", "TEXT DEFAULT 'upload' NOT NULL"),
        ("videos", "catalog_path", "TEXT"),
        ("videos", "catalog_dataset_id", "INTEGER"),
        ("videos", "n_frames", "INTEGER"),
        ("videos", "notes", "TEXT"),
        ("videos", "flagged", "BOOLEAN DEFAULT 0 NOT NULL"),
        ("projects", "catalog_dataset_id", "INTEGER"),
        ("projects", "catalog_dataset_name", "TEXT"),
        ("temporal_annotations", "frame_index", "INTEGER"),
        ("temporal_annotations", "confidence", "VARCHAR(20)"),
        ("temporal_annotations", "notes", "TEXT"),
        ("temporal_annotations", "fps", "FLOAT"),
        ("temporal_annotations", "fall_id", "INTEGER REFERENCES temporal_annotations(annotation_id)"),
        ("temporal_annotations", "snapped_from", "INTEGER"),
        ("bbox_annotations", "coordinate_space", "VARCHAR(20)"),
        ("bbox_annotations", "temporal_annotation_id", "INTEGER REFERENCES temporal_annotations(annotation_id)"),
    ]
    with eng.connect() as conn:
        for table, column, col_type in migrations:
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            if column not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
                conn.commit()


def _relax_temporal_not_null(eng, database_url: str):
    """Older databases declared start/end time+frame NOT NULL, which rejects single-frame
    annotations. SQLite can't drop NOT NULL in place, so rebuild the table (after a file backup)."""
    range_cols = {"start_time", "end_time", "start_frame", "end_frame"}
    with eng.connect() as conn:
        info = list(conn.execute(text("PRAGMA table_info(temporal_annotations)")))
    if not any(row[1] in range_cols and row[3] for row in info):
        return

    db_path = Path(database_url.replace("sqlite:///", ""))
    if db_path.is_file():
        backup = db_path.with_name(f"{db_path.name}.pre-migration-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(db_path, backup)
        logger.warning("Rebuilding temporal_annotations to allow single-frame labels; backup at %s", backup)

    table = Base.metadata.tables["temporal_annotations"]
    old_cols = [row[1] for row in info]
    cols = ", ".join(c for c in old_cols if c in table.columns)
    with eng.begin() as conn:
        conn.execute(text("ALTER TABLE temporal_annotations RENAME TO temporal_annotations_old"))
        table.create(conn)
        conn.execute(text(f"INSERT INTO temporal_annotations ({cols}) SELECT {cols} FROM temporal_annotations_old"))
        n_old = conn.execute(text("SELECT COUNT(*) FROM temporal_annotations_old")).scalar()
        n_new = conn.execute(text("SELECT COUNT(*) FROM temporal_annotations")).scalar()
        if n_old != n_new:
            raise RuntimeError(f"temporal_annotations migration copied {n_new}/{n_old} rows; rolled back")
        conn.execute(text("DROP TABLE temporal_annotations_old"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
