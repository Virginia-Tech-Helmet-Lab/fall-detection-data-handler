"""CLI entry points for label-dev, label-serve, label-build."""

import subprocess
import signal
import sys
import os


def dev():
    """Start FastAPI (port 8888, reload) + Vite dev server (port 3000) in parallel."""
    frontend_dir = os.path.join(os.path.dirname(__file__), "..", "..", "frontend")
    frontend_dir = os.path.normpath(frontend_dir)

    procs = []
    try:
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "label_software.main:app", "--reload", "--port", "8888"],
        ))
        procs.append(subprocess.Popen(
            ["npm", "run", "dev"],
            cwd=frontend_dir,
        ))
        for p in procs:
            p.wait()
    except KeyboardInterrupt:
        for p in procs:
            p.send_signal(signal.SIGTERM)
        sys.exit(0)


def serve():
    """Production: run uvicorn on port 8888."""
    subprocess.run(
        [sys.executable, "-m", "uvicorn", "label_software.main:app", "--host", "0.0.0.0", "--port", "8888"],
    )


def build():
    """Build the frontend for production."""
    frontend_dir = os.path.join(os.path.dirname(__file__), "..", "..", "frontend")
    frontend_dir = os.path.normpath(frontend_dir)
    subprocess.run(["npm", "run", "build"], cwd=frontend_dir, check=True)


def proxies():
    """Pre-build frame-accurate labeling proxies: label-proxies --project ID [--workers N]."""
    import argparse
    from concurrent.futures import ProcessPoolExecutor, as_completed

    from .config import settings
    from .database import init_db
    from . import database
    from .models import Video

    ap = argparse.ArgumentParser(description=proxies.__doc__)
    ap.add_argument("--project", type=int, required=True, help="Label-Software project_id")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    args = ap.parse_args()

    init_db(settings.database_url)
    db = database.SessionLocal()
    videos = db.query(Video).filter_by(project_id=args.project).all()
    todo = {}
    for v in videos:
        src = v.catalog_path if v.source_type == "catalog" and v.catalog_path else os.path.join(settings.upload_folder, v.filename)
        todo[v.video_id] = src
    print(f"{len(todo)} videos in project {args.project}; building with {args.workers} workers")

    failures = 0
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_build_one, src): vid for vid, src in todo.items()}
        for i, fut in enumerate(as_completed(futs), 1):
            vid = futs[fut]
            try:
                meta = fut.result()
                v = db.get(Video, vid)
                v.n_frames, v.framerate = meta["n_frames"], meta["fps"]
                v.resolution = f"{meta['width']}x{meta['height']}"
                v.duration = meta["n_frames"] / meta["fps"]
                db.commit()
                flag = "  [possible VFR]" if meta["possible_vfr"] else ""
                print(f"[{i}/{len(futs)}] ok   video {vid}: {meta['n_frames']} frames @ {meta['fps_rational']}{flag}")
            except Exception as e:
                failures += 1
                print(f"[{i}/{len(futs)}] FAIL video {vid} ({todo[vid]}): {e}")
    db.close()
    sys.exit(1 if failures else 0)


def _build_one(src):
    from .services.proxy import build_proxy
    return build_proxy(src)
