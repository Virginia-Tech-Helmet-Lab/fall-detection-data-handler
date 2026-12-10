"""Where new pictures begin in a video.

Some sources were recorded at a lower or variable rate and written at a higher container fps by
repeating pictures (e.g. Robinovich, KU Leuven). Frame i starts a new picture when more than
max(MIN_PIXELS, AREA_FRACTION * width * height) pixels differ from frame i-1 by more than
PIXEL_DELTA gray levels (after a 3x3 blur to suppress compression noise). Measured 2026-09-22:
repeated pictures change 0-9 px at 640x480 and up to ~190 px at 1920x1080 (compression noise);
real changes change 1,900+ px (small person, 640x480) and 220+ px even in quiet 1080p stretches.
Changes below 0.01% of the frame are visually indistinguishable, so treating them as repeats is safe.
A static scene is indistinguishable from a repeat; snapping is therefore capped (see routers).

Frames are decoded with cv2 in sequential order, i.e. the same frame indexing as the proxy and pose.
"""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from .proxy import _cache_key
from ..config import settings

PIXEL_DELTA = 25
MIN_PIXELS = 20
AREA_FRACTION = 1e-4
VERSION = 2
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pictures")
_jobs: dict = {}
_lock = threading.Lock()


def _path(source_path: str) -> str:
    return os.path.join(settings.proxy_cache, f"{_cache_key(source_path)}.pictures.v{VERSION}.json")


def compute(source_path: str) -> dict:
    cap = cv2.VideoCapture(source_path)
    prev, counts, min_changed = None, [None], None
    while True:
        ok, f = cap.read()
        if not ok:
            break
        g = cv2.GaussianBlur(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (3, 3), 0).astype(np.int16)
        if min_changed is None:
            min_changed = max(MIN_PIXELS, int(AREA_FRACTION * g.shape[0] * g.shape[1]))
        if prev is not None:
            counts.append(int((np.abs(g - prev) > PIXEL_DELTA).sum()))
        prev = g
    cap.release()
    starts = [i for i, c in enumerate(counts) if c is None or c > min_changed]
    data = {"version": VERSION, "pixel_delta": PIXEL_DELTA, "min_changed_pixels": min_changed,
            "n_frames": len(counts), "starts": starts, "changed_pixels": counts[1:]}
    tmp = _path(source_path) + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, _path(source_path))
    return data


def read(source_path: str) -> dict | None:
    p = _path(source_path)
    if os.path.isfile(p):
        with open(p) as fh:
            return json.load(fh)
    return None


def status(source_path: str) -> dict:
    """{'status': 'ready', starts...} | {'status': 'building'}; starts a background computation if needed."""
    data = read(source_path)
    if data:
        return {"status": "ready", **data}
    key = _path(source_path)
    with _lock:
        fut = _jobs.get(key)
        if fut is None or (fut.done() and fut.exception() is not None):
            _jobs[key] = fut = _executor.submit(compute, source_path)
    if fut.done() and fut.exception() is None:
        return {"status": "ready", **fut.result()}
    if fut.done():
        return {"status": "error", "error": str(fut.exception())}
    return {"status": "building"}


def picture_start(starts: list[int], frame: int) -> int:
    """First frame of the picture shown at `frame` (largest start <= frame)."""
    lo, hi = 0, len(starts) - 1
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if starts[mid] <= frame:
            best = starts[mid]
            lo = mid + 1
        else:
            hi = mid - 1
    return best
