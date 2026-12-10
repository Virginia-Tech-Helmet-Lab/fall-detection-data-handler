"""End-to-end test of the fall-centric labeling workflow (FallPanel) in a real browser.

Video A repeats every picture 3 times (10 fps recorded, 30 fps file); video B is a normal 25 fps clip.
Checks: contacts impossible without a fall; fall start / contact snap to the first frame of a repeated
picture; ']' jumps to the next new picture; contact label + box saved together inside the fall;
duplicate part asks first; a fall cannot end before its last contact; 'Mark done' blocks an open fall and
passes a complete video; 'No fall in this video' works.

    BROWSER=firefox uvx --with playwright python scripts/e2e/fall_flow_test.py
"""
import glob
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

S = os.environ.get("E2E_TMP", os.path.dirname(os.path.abspath(__file__)))
BROWSER = os.environ.get("BROWSER", "chromium")
PORT = 8934
BASE = f"http://127.0.0.1:{PORT}"
EVENTS = ["head", "left_shoulder", "right_shoulder", "left_elbow", "right_elbow", "left_hand", "right_hand",
          "left_hip", "right_hip", "left_knee", "right_knee", "back", "other_contact", "Fall",
          "EXCLUDE_no_fall", "EXCLUDE_contact_not_visible", "EXCLUDE_other"]
PARTS = [e for e in EVENTS if e != "Fall" and not e.startswith("EXCLUDE")]
failures, dialogs = [], []


def api(path, data=None, method=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"}, method=method)
    return json.load(urllib.request.urlopen(req))


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def make(name, src, vf):
    p = os.path.join(S, name)
    if not os.path.exists(p):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, *(["-vf", vf] if vf else []),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", p], check=True)
    return p


A = make("flow_repeated.mp4", "testsrc2=size=640x360:rate=10:duration=3", "fps=30")
B = make("flow_normal.mp4", "testsrc2=size=640x360:rate=25:duration=2", None)

env = dict(os.environ, LABEL_DATABASE_URL=f"sqlite:///{S}/flow_test.db", LABEL_UPLOAD_FOLDER=f"{S}/uploads")
if os.path.exists(f"{S}/flow_test.db"):
    os.remove(f"{S}/flow_test.db")
srv = subprocess.Popen(["uv", "run", "--quiet", "uvicorn", "label_software.main:app", "--port", str(PORT)],
                       cwd="/projects/helmetlab1/Label-Software", env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(60):
        try:
            urllib.request.urlopen(BASE + "/api/videos"); break
        except Exception:
            time.sleep(1)
    pid = api("/api/projects", {"name": "Flow Test", "annotation_schema": {"event_types": EVENTS, "body_parts": PARTS}})["project"]["project_id"]
    conn = sqlite3.connect(f"{S}/flow_test.db")
    for i, path in enumerate([A, B], 1):
        conn.execute("INSERT INTO videos (video_id, filename, source_type, catalog_path, status, is_completed, project_id) "
                     "VALUES (?, ?, 'catalog', ?, 'pending', 0, ?)", (i, os.path.basename(path), path, pid))
    conn.commit(); conn.close()
    for vid in (1, 2):
        while api(f"/api/videos/{vid}/frame-info")["status"] != "ready":
            time.sleep(0.5)
        while api(f"/api/videos/{vid}/pictures")["status"] != "ready":
            time.sleep(0.5)
    starts = api("/api/videos/1/pictures")["starts"]
    print("video A picture starts:", starts[:8])

    with sync_playwright() as p:
        exe = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/*/chrome"))[0] if BROWSER == "chromium" else None
        b = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if BROWSER == "chromium" else p.firefox.launch()
        page = b.new_page(viewport={"width": 1600, "height": 1000})
        answer = {"next": "accept"}

        def on_dialog(d):
            dialogs.append(d.message)
            (d.accept() if answer["next"] == "accept" else d.dismiss())
        page.on("dialog", on_dialog)

        page.goto(BASE + "/")
        page.evaluate(f"() => {{ localStorage.setItem('currentProjectId','{pid}'); localStorage.setItem('annotator_name','Flow'); }}")
        page.reload()
        page.goto(BASE + "/#/labeling")

        def open_video(vid, name):
            page.get_by_text(name, exact=True).click()
            page.wait_for_function(f"() => {{ const v=document.querySelector('video.video-element'); "
                                   f"return v && v.src.endsWith('/video-file/{vid}') && v.readyState >= 2; }}", timeout=120000)
            page.wait_for_timeout(1200)   # let picture list load

        def frame():
            return int(page.inner_text(".time-display strong"))

        def goto(f):
            page.fill(".goto-frame input", str(f)); page.press(".goto-frame input", "Enter"); page.wait_for_timeout(400)

        def draw_box():
            c = page.locator("[data-testid=bbox-canvas]").bounding_box()
            x0, y0 = c["x"] + c["width"] * 0.4, c["y"] + c["height"] * 0.3
            page.mouse.move(x0, y0); page.mouse.down()
            page.mouse.move(x0 + 60, y0 + 50, steps=5); page.mouse.up()
            page.wait_for_selector(".bbox-modal-confirm")
            page.keyboard.press("Enter")
            page.wait_for_timeout(700)

        # ---------------- video A: repeated pictures ----------------
        open_video(1, "flow_repeated.mp4")
        check(page.locator(".part-btn").first.is_disabled(), "contact buttons disabled before a fall exists")
        goto(7)
        check("same picture since frame 6" in page.inner_text(".time-display"), "repeat indicator shows 'same picture since frame 6' on frame 7")
        page.get_by_role("button", name="Start fall at frame 7").click()
        page.wait_for_timeout(600)
        falls = [a for a in api("/api/annotations/1") if a["label"] == "Fall"]
        check(len(falls) == 1 and falls[0]["start_frame"] == 6 and falls[0]["snapped_from"] == 7, f"fall start snapped 7 -> 6 ({falls})")
        check(page.locator(".label-toast").count() == 1, "notice shown for the moved fall start")
        page.keyboard.press("]")
        page.wait_for_timeout(400)
        check(frame() == 9, f"']' jumps to the next new picture (frame {frame()})")
        page.keyboard.press("ArrowRight"); page.keyboard.press("ArrowRight"); page.wait_for_timeout(400)
        check(frame() == 11, f"arrows step single frames (frame {frame()})")
        page.get_by_role("button", name="R knee").click()
        page.wait_for_function("() => document.querySelector('[data-testid=bbox-canvas]').style.cursor === 'crosshair'")
        draw_box()
        anns = api("/api/annotations/1"); boxes = api("/api/bbox-annotations/1")
        rk = [a for a in anns if a["label"] == "right_knee"]
        check(len(rk) == 1 and rk[0]["frame_index"] == 9 and rk[0]["snapped_from"] == 11 and rk[0]["fall_id"] == falls[0]["annotation_id"],
              f"contact saved at picture start 9 (from 11), inside the fall ({rk})")
        check(len(boxes) == 1 and boxes[0]["temporal_annotation_id"] == rk[0]["annotation_id"] and boxes[0]["frame_index"] == 9,
              "box saved with the contact on the same frame")
        check(frame() == 9, f"player jumped to the saved frame (frame {frame()})")
        answer["next"] = "dismiss"
        page.get_by_role("button", name="R knee").click()
        page.wait_for_timeout(300)
        check(any("already labeled in this fall" in d for d in dialogs), "re-using a body part in the same fall asks first")
        check(page.locator("[data-testid=bbox-canvas]").evaluate("c => c.style.cursor") != "crosshair", "dismissing the duplicate prompt does not arm drawing")
        goto(8)
        check(page.get_by_role("button", name="End fall at frame 8").is_disabled(), "cannot end the fall before its last contact")
        dialogs.clear(); answer["next"] = "accept"
        page.get_by_role("button", name="Mark done").click(); page.wait_for_timeout(400)
        check(any("still open" in d for d in dialogs), "Mark done blocks while a fall is open")
        goto(30)
        page.get_by_role("button", name="End fall at frame 30").click(); page.wait_for_timeout(600)
        f = [a for a in api("/api/annotations/1") if a["label"] == "Fall"][0]
        check(f["end_frame"] == 30, f"fall ended at 30 ({f['end_frame']})")
        dialogs.clear()
        page.get_by_role("button", name="Mark done").click(); page.wait_for_timeout(600)
        check(not any("Not done yet" in d for d in dialogs), f"Mark done passes for a complete video ({dialogs})")
        vids = {v["video_id"]: v for v in api(f"/api/videos?project_id={pid}")["videos"]}
        check(vids[1]["is_completed"], "video A marked done")

        # ---------------- video notes + flag ----------------
        page.fill(".video-note textarea", "fell only to their knees - keep?")
        page.locator(".video-note textarea").evaluate("el => el.blur()")   # blur -> save
        page.wait_for_timeout(600)
        meta = [v for v in api(f"/api/videos?project_id={pid}")["videos"] if v["video_id"] == 1][0]
        check(meta["notes"] == "fell only to their knees - keep?", f"video note saved ({meta['notes']})")
        page.check(".note-actions input[type=checkbox]")
        page.wait_for_timeout(600)
        meta = [v for v in api(f"/api/videos?project_id={pid}")["videos"] if v["video_id"] == 1][0]
        check(meta["flagged"] is True, "video flagged for review")
        check("knees" in page.inner_text(".video-items"), "note shown in the video list")
        page.reload(); page.goto(BASE + "/#/labeling")
        open_video(1, "flow_repeated.mp4")
        check("knees" in page.input_value(".video-note textarea"), "note persists after reload")
        check(page.is_checked(".note-actions input[type=checkbox]"), "flag persists after reload")

        # ---------------- video B: no fall ----------------
        open_video(2, "flow_normal.mp4")
        page.get_by_role("button", name="No fall in this video").click(); page.wait_for_timeout(500)
        check(any(a["label"] == "EXCLUDE_no_fall" for a in api("/api/annotations/2")), "'No fall in this video' saved")
        check(page.get_by_role("button", name="Start fall at frame 0").is_disabled(), "cannot start a fall after marking 'no fall'")
        dialogs.clear()
        page.get_by_role("button", name="Mark done").click(); page.wait_for_timeout(500)
        check(not any("Not done yet" in d for d in dialogs), "Mark done passes for a no-fall video")
        b.close()
finally:
    srv.terminate()
print(f"\n{'ALL PASSED' if not failures else f'{len(failures)} FAILED'} ({BROWSER})")
sys.exit(1 if failures else 0)
