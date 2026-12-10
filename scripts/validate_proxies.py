"""Validate that labeling proxies are frame-exact against the source's cv2 decode order.

For each video: build the proxy, then decode source and proxy in lockstep and check
  1. equal frame counts (== pose JSON frame count when --pose-dir is given),
  2. the barcode in proxy frame i reads i,
  3. proxy frame i's picture matches source frame i better than frames i-1 / i+1
     (checked only where consecutive source frames differ, i.e. the offset is identifiable),
  4. picture fidelity (PSNR of the content region).

Usage:
    uv run python scripts/validate_proxies.py VIDEO [VIDEO ...] [--pose-json P ...]
"""

import argparse
import json
import sys

import cv2
import numpy as np

from label_software.services.proxy import build_proxy, proxy_paths, read_barcode


def psnr(a, b):
    mse = np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2)
    return 99.0 if mse == 0 else 10 * np.log10(255.0 ** 2 / mse)


def validate(video: str, pose_json: str | None = None) -> bool:
    meta = build_proxy(video)
    mp4, _ = proxy_paths(video)
    h, w = meta["height"], meta["width"]
    src, prx = cv2.VideoCapture(video), cv2.VideoCapture(mp4)

    prev_s = None
    n = 0
    barcode_err = []
    psnrs = []
    ident = mis = 0
    pending = None  # (proxy_i, src_i-1, src_i) waiting for src_i+1
    while True:
        ok_s, fs = src.read()
        ok_p, fp = prx.read()
        if not ok_s or not ok_p:
            extra_s, extra_p = ok_s, ok_p
            break
        if read_barcode(fp, h, meta["bar_height"], meta["barcode_cell"]) != n:
            barcode_err.append(n)
        c = fp[:h, :w]
        psnrs.append(psnr(fs, c))
        # offset check for frame n-1 now that source frame n is known
        if pending is not None:
            p_c, s_prev, s_cur = pending
            if psnr(s_prev, s_cur) < 35 and psnr(s_cur, fs) < 35:  # both neighbours distinguishable
                ident += 1
                if not (psnr(s_cur, p_c) > psnr(s_prev, p_c) and psnr(s_cur, p_c) > psnr(fs, p_c)):
                    mis += 1
        pending = (c, prev_s if prev_s is not None else fs, fs)
        prev_s = fs
        n += 1

    pose_n = None
    if pose_json:
        pose_n = len(json.load(open(pose_json))["frames"])
    ok = (not extra_s and not extra_p and n == meta["n_frames"] and not barcode_err and mis == 0
          and (pose_n is None or pose_n == n))
    print(f"{'OK ' if ok else 'FAIL'} {video}\n"
          f"     fps={meta['fps_rational']} n={n} meta_n={meta['n_frames']} pose_n={pose_n} "
          f"leftover(src={extra_s}, proxy={extra_p}) barcode_errors={len(barcode_err)} "
          f"identifiable={ident} misaligned={mis} psnr_median={np.median(psnrs):.1f}dB "
          f"psnr_min={np.min(psnrs):.1f}dB vfr_flag={meta['possible_vfr']} "
          f"src={meta['source_codec']}/{meta['source_pix_fmt']} {w}x{h}")
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--pose-json", nargs="*", default=[])
    a = ap.parse_args()
    poses = a.pose_json + [None] * (len(a.videos) - len(a.pose_json))
    results = [validate(v, p) for v, p in zip(a.videos, poses)]
    sys.exit(0 if all(results) else 1)
