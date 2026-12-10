"""Drive the real labeling UI: step with keys / play+pause, save labels, and verify the stored
frame_index equals the frame stamped in the pixels on screen."""
import glob, json, os, random, sqlite3, subprocess, sys, time, urllib.request

from playwright.sync_api import sync_playwright

S = os.environ.get("E2E_TMP", os.path.dirname(os.path.abspath(__file__)))
PORT = 8932
VIDEOS = sys.argv[1:]
BASE = f"http://127.0.0.1:{PORT}"

READ_STAMP = """(info) => {
  const v = document.querySelector('video.video-element');
  const c = document.createElement('canvas'); c.width = info.proxy_width; c.height = info.bar_height;
  const ctx = c.getContext('2d');
  ctx.drawImage(v, 0, info.height, info.proxy_width, info.bar_height, 0, 0, info.proxy_width, info.bar_height);
  const cell = info.barcode_cell, yc = Math.floor(info.bar_height / 2), r = Math.max(1, Math.floor(cell / 4));
  let value = 0;
  for (let k = 0; k < 20; k++) {
    const xc = cell + k * cell + Math.floor(cell / 2);
    const px = ctx.getImageData(xc - r, yc - r, 2 * r + 1, 2 * r + 1).data;
    let s = 0; for (let p = 0; p < px.length; p += 4) s += (px[p] + px[p+1] + px[p+2]) / 3;
    value = (value << 1) | (s / (px.length / 4) > 127 ? 1 : 0);
  }
  return value;
}"""


def api(path, data=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


env = dict(os.environ, LABEL_DATABASE_URL=f"sqlite:///{S}/ui_test.db", LABEL_UPLOAD_FOLDER=f"{S}/uploads")
if os.path.exists(f"{S}/ui_test.db"):
    os.remove(f"{S}/ui_test.db")
srv = subprocess.Popen(["uv", "run", "--quiet", "uvicorn", "label_software.main:app", "--port", str(PORT)],
                       cwd="/projects/helmetlab1/Label-Software", env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
failures = []
try:
    for _ in range(60):
        try:
            urllib.request.urlopen(BASE + "/api/videos"); break
        except Exception:
            time.sleep(1)
    proj = api("/api/projects", {"name": "UI Test",
                                 "annotation_schema": {"event_types": ["left_hand", "right_knee", "head"], "body_parts": []}})
    pid = proj.get("project_id") or proj["project"]["project_id"]
    conn = sqlite3.connect(f"{S}/ui_test.db")
    for i, v in enumerate(VIDEOS, 1):
        conn.execute("INSERT INTO videos (video_id, filename, source_type, catalog_path, status, is_completed, project_id) "
                     "VALUES (?, ?, 'catalog', ?, 'pending', 0, ?)", (i, f"{i}_{os.path.basename(v)}", v, pid))
    conn.commit(); conn.close()

    BROWSER = os.environ.get("BROWSER", "chromium")  # chromium | firefox
    exe = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/*/chrome"))[0] if BROWSER == "chromium" else None
    with sync_playwright() as p:
        b = (p.chromium.launch(executable_path=exe, args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"]) if BROWSER == "chromium" else p.firefox.launch(firefox_user_prefs={"media.autoplay.default": 0}))
        page = b.new_page(viewport={"width": 1600, "height": 1000})
        page.on("dialog", lambda d: (failures.append(f"unexpected dialog: {d.message}"), d.dismiss()))
        page.goto(BASE + "/")
        page.evaluate(f"() => {{ localStorage.setItem('currentProjectId', '{pid}'); localStorage.setItem('annotator_name', 'UITester'); }}")
        page.reload()                      # app reads the saved project on load
        page.goto(BASE + "/#/labeling")
        page.wait_for_function("() => [...document.querySelectorAll('.annotation-panel select option, .video-items li')].length > 0 || true")
        for vid, path in enumerate(VIDEOS, 1):
            page.get_by_text(f"{vid}_{os.path.basename(path)}").click()
            page.wait_for_function(f"() => {{ const v=document.querySelector('video.video-element'); return v && v.src.endsWith('/video-file/{vid}') && v.readyState >= 2; }}", timeout=600_000)
            info = api(f"/api/videos/{vid}/frame-info")
            while api(f"/api/videos/{vid}/pictures")["status"] != "ready":
                time.sleep(0.5)
            page.wait_for_timeout(2500)   # player polls the picture list every 2 s
            n, rng = info["n_frames"], random.Random(vid)
            page.wait_for_timeout(500)

            def displayed():
                return int(page.inner_text(".time-display strong"))

            def check_and_save(tag, label="left_hand"):
                page.wait_for_timeout(250)   # let the seek present + stamp read settle
                d, stamp = displayed(), page.evaluate(READ_STAMP, info)
                if page.locator(".stamp-mismatch").count():
                    failures.append(f"{os.path.basename(path)} {tag}: mismatch banner shown: {page.inner_text('.stamp-mismatch')}")
                page.select_option(".annotation-panel .label-select-row select >> nth=0", label)
                page.click(".annotation-panel .save-button")
                page.wait_for_timeout(300)
                anns = api(f"/api/annotations/{vid}")
                saved = max(anns, key=lambda a: a["annotation_id"])["frame_index"]
                # the server stores the first frame of the (repeated) picture shown, capped at 0.5 s
                starts = api(f"/api/videos/{vid}/pictures").get("starts") or [0]
                ps = max(x for x in starts if x <= d)
                expected = ps if d - ps <= max(1, round(info["fps"] / 2)) else d
                ok = d == stamp and saved == expected
                if ok and expected != d:
                    page.wait_for_timeout(500)   # UI should have jumped to the saved frame
                    if displayed() != expected:
                        failures.append(f"{os.path.basename(path)} {tag}: UI did not jump to snapped frame {expected}")
                if not ok:
                    failures.append(f"{os.path.basename(path)} {tag}: displayed={d} stamp={stamp} saved={saved} expected={expected}")
                return ok, d

            results = []
            # keyboard stepping from frame 0
            for k in range(7):
                page.keyboard.press("ArrowRight")
            results.append(check_and_save("7x right")[0])
            page.keyboard.press("ArrowUp"); page.keyboard.press("ArrowUp"); page.keyboard.press("ArrowLeft")
            results.append(check_and_save("+20-1")[0])
            # go-to-frame box
            target = rng.randrange(n)
            page.fill(".goto-frame input", str(target)); page.press(".goto-frame input", "Enter")
            ok, d = check_and_save(f"goto {target}")
            results.append(ok and d == target)
            if d != target:
                failures.append(f"goto {target} landed on {d}")
            # play, check Save disabled, then pause at an arbitrary moment
            for trial in range(3):
                page.keyboard.press("Space")
                page.wait_for_timeout(rng.randint(300, 1200))
                page.select_option(".annotation-panel .label-select-row select >> nth=0", "head")
                if page.is_enabled(".annotation-panel .save-button"):
                    failures.append("Save enabled during playback")
                page.keyboard.press("Space")
                results.append(check_and_save(f"play/pause #{trial}", "head")[0])
            # End key
            page.keyboard.press("End")
            ok, d = check_and_save("End")
            results.append(ok and d == n - 1)
            print(f"{'OK ' if all(results) else 'FAIL'} {os.path.basename(path)}: {sum(results)}/{len(results)} label checks")
        b.close()
finally:
    srv.terminate()
for f in failures:
    print("  !", f)
sys.exit(1 if failures else 0)
