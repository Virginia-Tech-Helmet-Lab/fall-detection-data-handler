import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path

import pytest

# Settings are read at import time, so isolate every path before importing the app.
_TMP = Path(tempfile.mkdtemp(prefix="label-tests-"))
os.environ["LABEL_DATABASE_URL"] = f"sqlite:///{_TMP / 'app.db'}"
os.environ["LABEL_UPLOAD_FOLDER"] = str(_TMP / "uploads")
os.environ["LABEL_CATALOG_DB_PATH"] = str(_TMP / "catalog.db")
os.environ["LABEL_CATALOG_DATA_ROOT"] = str(_TMP / "catalog-data")
os.environ["LABEL_FRONTEND_DIST"] = str(_TMP / "no-dist")


@pytest.fixture(scope="session")
def tmp_root():
    return _TMP


@pytest.fixture(scope="session")
def synthetic_video(tmp_root):
    """MPEG-4 Part 2 AVI with B-frames (like KU Leuven / multicam sources), 25 fps, 60 frames."""
    path = tmp_root / "synthetic.avi"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2.4",
         "-vf", "format=rgb24,pad=321:241",   # odd size on purpose (pad in RGB: 4:2:0 rounds to even)
         "-c:v", "mpeg4", "-bf", "2", "-q:v", "3", str(path)],
        check=True,
    )
    return str(path)


@pytest.fixture(scope="session")
def repeated_video(tmp_root):
    """30 fps container where every picture repeats 3 times (recorded at 10 fps), 60 frames.
    testsrc2 animates every picture, so each new picture is unmistakable."""
    path = tmp_root / "repeated.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10:duration=2",
         "-vf", "fps=30", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return str(path)


@pytest.fixture(scope="session")
def catalog(tmp_root, synthetic_video, repeated_video):
    """Minimal catalog.db with one raw dataset whose folder also contains a derived pose folder."""
    data = tmp_root / "catalog-data" / "rawset"
    (data / "pose-yolo11" / "annotated_videos").mkdir(parents=True)
    os.symlink(synthetic_video, data / "fall-01.avi")
    os.symlink(repeated_video, data / "fall-02.mp4")
    os.symlink(synthetic_video, data / "pose-yolo11" / "annotated_videos" / "fall-01_annotated.avi")
    overlay = tmp_root / "catalog-data" / "rawset-overlay" / "annotated_videos"
    overlay.mkdir(parents=True)

    conn = sqlite3.connect(tmp_root / "catalog.db")
    conn.executescript("""
        CREATE TABLE datasets (id INTEGER PRIMARY KEY, name TEXT UNIQUE, description TEXT, modality TEXT, domain TEXT);
        CREATE TABLE dataset_stats (dataset_id INTEGER, num_samples INTEGER, total_size_bytes INTEGER,
                                    format TEXT, resolution TEXT, fps REAL);
        CREATE TABLE storage_locations (id INTEGER PRIMARY KEY, dataset_id INTEGER, path TEXT, is_primary INTEGER);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE dataset_tags (dataset_id INTEGER, tag_id INTEGER);
        CREATE TABLE annotations (id INTEGER PRIMARY KEY AUTOINCREMENT, dataset_id INTEGER NOT NULL, name TEXT NOT NULL,
            annotation_type TEXT NOT NULL, format TEXT NOT NULL, path TEXT, num_annotations INTEGER,
            created_by TEXT, notes TEXT, UNIQUE(dataset_id, name));
        CREATE TABLE annotation_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, dataset_id INTEGER NOT NULL,
            name TEXT NOT NULL, version INTEGER NOT NULL, annotation_type TEXT NOT NULL, format TEXT NOT NULL,
            path TEXT NOT NULL, num_annotations INTEGER, created_by TEXT, notes TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')), UNIQUE(dataset_id, name, version));
    """)
    conn.execute("INSERT INTO datasets VALUES (1, 'rawset', '', 'video', 'falls')")
    conn.execute("INSERT INTO datasets VALUES (2, 'rawset-pose-annotated', '', 'video', 'falls')")
    conn.execute("INSERT INTO storage_locations VALUES (1, 1, ?, 1)", (str(data),))
    conn.execute("INSERT INTO storage_locations VALUES (2, 2, ?, 1)", (str(overlay),))
    conn.commit()
    conn.close()
    return tmp_root / "catalog.db"


@pytest.fixture(scope="session")
def client(catalog):
    from fastapi.testclient import TestClient
    from label_software.main import app

    with TestClient(app) as c:
        yield c
