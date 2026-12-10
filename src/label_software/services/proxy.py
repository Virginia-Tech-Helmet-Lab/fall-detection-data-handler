"""Frame-accurate labeling proxies.

Pose keypoints (Pose-Detection) are indexed by the sequential ``cv2.VideoCapture.read()``
order of the *source* file. Browser playback of the source (or of a generic ffmpeg
transcode) does not guarantee that mapping: AVIs with packed B-frames carry frames with no
timestamps, the first frame can sit at t>0, and edit lists shift presentation time.

A proxy is built by decoding the source with cv2 — the same decoder that produced the pose
frame_ids — and re-encoding every decoded frame, in order, at a constant frame rate with no
B-frames. Proxy frame i is therefore source frame i and is presented over
[i/fps, (i+1)/fps). A bar under the picture carries frame i as text (for the labeler) and as
a 20-bit barcode (for automated checks, see ``read_barcode``). The picture itself is not
altered; the bar is appended below it.
"""

import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from fractions import Fraction

import cv2
import numpy as np

from ..config import settings

logger = logging.getLogger(__name__)

PROXY_VERSION = 1
BARCODE_BITS = 20
FRAME_INDEX_BASIS = "cv2.VideoCapture.read() sequential order of source, 0-based"
FFMPEG_BIN = shutil.which("ffmpeg") or "/apps/arch/software/FFmpeg/7.1.2-GCCcore-14.3.0/bin/ffmpeg"
FFPROBE_BIN = shutil.which("ffprobe") or "/apps/arch/software/FFmpeg/7.1.2-GCCcore-14.3.0/bin/ffprobe"


class ProxyError(RuntimeError):
    pass


# OpenCV 4.13.0's FFmpeg backend corrupts frames (and its heap) when decoding uncompressed
# rawvideo AVIs such as Le2i: most of each frame comes back black. 4.10-4.12 decode them
# byte-identically to ffmpeg. Verified 2026-09-21. Refuse to build proxies with a broken decoder.
BROKEN_OPENCV = ("4.13.0",)


# ---------------------------------------------------------------------------
# Paths and metadata
# ---------------------------------------------------------------------------

def _cache_key(source_path: str) -> str:
    st = os.stat(source_path)
    raw = f"{os.path.realpath(source_path)}|{st.st_size}|{st.st_mtime_ns}|v{PROXY_VERSION}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def proxy_paths(source_path: str) -> tuple[str, str]:
    key = _cache_key(source_path)
    base = os.path.join(settings.proxy_cache, key)
    return base + ".mp4", base + ".json"


def read_meta(source_path: str) -> dict | None:
    mp4, meta_path = proxy_paths(source_path)
    if os.path.isfile(mp4) and os.path.isfile(meta_path):
        with open(meta_path) as f:
            return json.load(f)
    return None


def _probe_stream(path: str) -> dict:
    out = subprocess.run(
        [FFPROBE_BIN, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,pix_fmt,width,height,r_frame_rate,avg_frame_rate,nb_frames",
         "-of", "json", path],
        capture_output=True, text=True, timeout=60,
    )
    streams = json.loads(out.stdout or "{}").get("streams", [])
    if not streams:
        raise ProxyError(f"ffprobe found no video stream in {path}: {out.stderr.strip()[:300]}")
    return streams[0]


def _parse_rate(rate: str | None) -> Fraction | None:
    try:
        fr = Fraction(rate)
        return fr if fr > 0 else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


# ---------------------------------------------------------------------------
# Frame stamp
# ---------------------------------------------------------------------------

def _bar_geometry(width: int, height: int) -> tuple[int, int, int]:
    """Return (padded_width, bar_height, cell) with even output dimensions for yuv420p."""
    out_w = width + (width % 2)
    bar_h = max(24, int(round(height * 0.06)))
    if (height + bar_h) % 2:
        bar_h += 1
    cell = max(4, min(bar_h // 2, out_w // (2 * BARCODE_BITS + 4)))
    return out_w, bar_h, cell


def _draw_stamp(bar: np.ndarray, index: int, cell: int):
    bar[:] = 40
    bar_h = bar.shape[0]
    y0, y1 = (bar_h - cell) // 2, (bar_h - cell) // 2 + cell
    for k in range(BARCODE_BITS):
        bit = (index >> (BARCODE_BITS - 1 - k)) & 1
        x0 = cell + k * cell
        bar[y0:y1, x0:x0 + cell] = 255 if bit else 0
    text_x = cell * (BARCODE_BITS + 2)
    label = f"frame {index}"
    scale = max(0.35, bar_h / 48)
    cv2.putText(bar, label, (text_x, int(bar_h * 0.72)), cv2.FONT_HERSHEY_SIMPLEX, scale,
                (255, 255, 255), max(1, int(scale * 2)), cv2.LINE_AA)


def read_barcode(frame_bgr: np.ndarray, content_height: int, bar_h: int, cell: int) -> int:
    """Decode the frame index stamped by ``_draw_stamp`` from a decoded proxy frame."""
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY) if frame_bgr.ndim == 3 else frame_bgr
    yc = content_height + bar_h // 2
    value = 0
    for k in range(BARCODE_BITS):
        xc = cell + k * cell + cell // 2
        patch = gray[yc - cell // 4: yc + cell // 4 + 1, xc - cell // 4: xc + cell // 4 + 1]
        value = (value << 1) | int(patch.mean() > 127)
    return value


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def build_proxy(source_path: str) -> dict:
    """Build (or return cached) proxy for ``source_path``. Returns the metadata dict."""
    cached = read_meta(source_path)
    if cached:
        return cached
    if cv2.__version__ in BROKEN_OPENCV:
        raise ProxyError(f"OpenCV {cv2.__version__} is known to corrupt frames; install opencv-python<4.13")

    os.makedirs(settings.proxy_cache, exist_ok=True)
    mp4_path, meta_path = proxy_paths(source_path)
    tmp_mp4 = mp4_path + f".tmp-{os.getpid()}-{threading.get_ident()}.mp4"

    stream = _probe_stream(source_path)
    r_rate = _parse_rate(stream.get("r_frame_rate"))
    avg_rate = _parse_rate(stream.get("avg_frame_rate"))

    cap = cv2.VideoCapture(source_path)
    if not cap.isOpened():
        raise ProxyError(f"cv2 could not open {source_path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cv2_fps = cap.get(cv2.CAP_PROP_FPS)
    header_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or None

    # Nominal rate: container r_frame_rate as an exact rational, unless implausible
    # (some AVI/MKV headers report timebase-like values); then avg_frame_rate, then cv2.
    def plausible(fr):
        return fr is not None and 1 <= fr <= 240
    fps = next((fr for fr in (r_rate, avg_rate) if plausible(fr)), None)
    if fps is None and 1 <= cv2_fps <= 240:
        fps = Fraction(cv2_fps).limit_denominator(1001)
    if fps is None:
        raise ProxyError(f"Cannot determine frame rate of {source_path}")

    out_w, bar_h, cell = _bar_geometry(width, height)
    out_h = height + bar_h
    gop = 12
    cmd = [
        FFMPEG_BIN, "-v", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{out_w}x{out_h}",
        "-framerate", f"{fps.numerator}/{fps.denominator}", "-i", "-",
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-bf", "0", "-g", str(gop), "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", tmp_mp4,
    ]
    errlog = tempfile.TemporaryFile()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errlog)
    canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    n = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if frame.shape[0] != height or frame.shape[1] != width:
                raise ProxyError(f"Frame {n} of {source_path} has shape {frame.shape[:2]}, expected {(height, width)}")
            canvas[:height, :width] = frame
            _draw_stamp(canvas[height:], n, cell)
            proc.stdin.write(canvas.tobytes())
            n += 1
        proc.stdin.close()
        if proc.wait() != 0:
            errlog.seek(0)
            raise ProxyError(f"ffmpeg failed for {source_path}: {errlog.read().decode(errors='replace')[-500:]}")
    except BaseException:
        proc.kill()
        if os.path.exists(tmp_mp4):
            os.remove(tmp_mp4)
        raise
    finally:
        cap.release()
        errlog.close()

    if n == 0:
        os.remove(tmp_mp4)
        raise ProxyError(f"cv2 decoded 0 frames from {source_path}")

    # Verify the encoded proxy: one packet per decoded source frame, first frame at t=0.
    check = subprocess.run(
        [FFPROBE_BIN, "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets,start_time", "-of", "json", tmp_mp4],
        capture_output=True, text=True, timeout=120,
    )
    st = json.loads(check.stdout)["streams"][0]
    n_packets = int(st.get("nb_read_packets", -1))
    start_time = float(st.get("start_time", "nan"))
    if n_packets != n or abs(start_time) > 1e-6:
        os.remove(tmp_mp4)
        raise ProxyError(f"Proxy verification failed for {source_path}: "
                         f"{n_packets} packets for {n} frames, start_time={start_time}")

    meta = {
        "proxy_version": PROXY_VERSION,
        "source_path": os.path.realpath(source_path),
        "source_size": os.path.getsize(source_path),
        "source_codec": stream.get("codec_name"),
        "source_pix_fmt": stream.get("pix_fmt"),
        "source_r_frame_rate": stream.get("r_frame_rate"),
        "source_avg_frame_rate": stream.get("avg_frame_rate"),
        "source_header_frames": header_frames,
        # r != avg suggests variable frame rate: frame indices stay exact, but times derived
        # as index/fps are nominal. Flag it so downstream analysis can check.
        "possible_vfr": bool(r_rate and avg_rate and r_rate != avg_rate),
        "fps": float(fps),
        "fps_rational": f"{fps.numerator}/{fps.denominator}",
        "n_frames": n,
        "frame_index_basis": FRAME_INDEX_BASIS,
        "decoder": f"opencv {cv2.__version__}",
        "width": width,
        "height": height,
        "proxy_width": out_w,
        "proxy_height": out_h,
        "bar_height": bar_h,
        "barcode_cell": cell,
        "gop": gop,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    os.replace(tmp_mp4, mp4_path)
    tmp_meta = meta_path + ".tmp"
    with open(tmp_meta, "w") as f:
        json.dump(meta, f, indent=2)
    os.replace(tmp_meta, meta_path)
    return meta


# ---------------------------------------------------------------------------
# Background builds (so HTTP requests never block for minutes behind a reverse proxy)
# ---------------------------------------------------------------------------

_executor = None
_jobs: dict[str, object] = {}
_lock = threading.Lock()


def _get_executor():
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(max_workers=settings.proxy_workers, thread_name_prefix="proxy")
    return _executor


def proxy_status(source_path: str) -> dict:
    """Return {'status': 'ready', **meta} | {'status': 'building'} | {'status': 'error', 'error': ...},
    starting a background build if needed."""
    meta = read_meta(source_path)
    if meta:
        return {"status": "ready", **meta}
    key = _cache_key(source_path)
    with _lock:
        fut = _jobs.get(key)
        if fut is None or (fut.done() and fut.exception() is None):
            fut = _get_executor().submit(build_proxy, source_path)
            _jobs[key] = fut
    if fut.done():
        exc = fut.exception()
        if exc is not None:
            with _lock:
                _jobs.pop(key, None)  # allow a retry on the next request
            return {"status": "error", "error": str(exc)}
        return {"status": "ready", **fut.result()}
    return {"status": "building"}
