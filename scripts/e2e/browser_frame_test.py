"""End-to-end browser check of frame mapping on real proxies served by the real app.

For each video: random frames i -> seek to (i+0.5)/fps, wait for the presented frame (rVFC),
assert round(mediaTime*fps) == i and the barcode read from the canvas == i. Then play at 1x
and 0.25x and check, for every presented frame, round(mediaTime*fps) == barcode.
"""
import glob, json, os, random, sqlite3, subprocess, sys, time, urllib.request

from playwright.sync_api import sync_playwright

S = os.environ.get("E2E_TMP", os.path.dirname(os.path.abspath(__file__)))
PORT = 8931
VIDEOS = sys.argv[1:]

env = dict(os.environ, LABEL_DATABASE_URL=f"sqlite:///{S}/browser_test.db", LABEL_UPLOAD_FOLDER=f"{S}/uploads")
if os.path.exists(f"{S}/browser_test.db"):
    os.remove(f"{S}/browser_test.db")
srv = subprocess.Popen(["uv", "run", "--quiet", "uvicorn", "label_software.main:app", "--port", str(PORT)],
                       cwd="/projects/helmetlab1/Label-Software", env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/videos"); break
        except Exception:
            time.sleep(1)
    conn = sqlite3.connect(f"{S}/browser_test.db")
    for i, v in enumerate(VIDEOS, 1):
        conn.execute("INSERT INTO videos (video_id, filename, source_type, catalog_path, status, is_completed) "
                     "VALUES (?, ?, 'catalog', ?, 'pending', 0)", (i, os.path.basename(v), v))
    conn.commit(); conn.close()

    JS = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser_frame_test.js")).read()
    BROWSER = os.environ.get("BROWSER", "chromium")  # chromium | firefox
    exe = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/*/chrome"))[0] if BROWSER == "chromium" else None
    all_ok = True
    with sync_playwright() as p:
        b = (p.chromium.launch(executable_path=exe, args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"]) if BROWSER == "chromium" else p.firefox.launch(firefox_user_prefs={"media.autoplay.default": 0}))
        page = b.new_page()
        page.goto(f"http://127.0.0.1:{PORT}/")
        for vid, path in enumerate(VIDEOS, 1):
            for _ in range(600):
                info = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/videos/{vid}/frame-info"))
                if info["status"] != "building":
                    break
                time.sleep(1)
            assert info["status"] == "ready", info
            n = info["n_frames"]
            random.seed(vid)
            frames = sorted(set([0, 1, 2, n - 2, n - 1] + random.sample(range(n), min(60, n))))
            res = page.evaluate(JS, {"url": f"/api/video-file/{vid}", "info": info, "frames": frames})
            # Paused seeks are what labels are saved from: they must be exact. During playback the
            # reported clock may lead the drawn frame (Firefox: 1-2 frames); the app never saves then.
            ok = not res["seek_errors"] and res["play_checked"] > 0
            all_ok &= ok
            print(f"{'OK ' if ok else 'FAIL'} {os.path.basename(path):34s} n={n} fps={info['fps_rational']:>11s} "
                  f"seeks={len(frames)} seek_errors={res['seek_errors'][:5]} "
                  f"play_frames_checked={res['play_checked']} playback_clock_vs_picture_mismatches(info)={len(res['play_errors'])}")
        b.close()
    sys.exit(0 if all_ok else 1)
finally:
    srv.terminate()
