"""End-to-end check that drawn boxes are stored in source-video pixels.

Synthetic videos contain a white rectangle at KNOWN source-pixel coordinates. For each browser,
window size and zoom level, the test locates the rectangle in a screenshot (i.e. where the user
sees it), drags a box around it with the mouse, saves, and compares the stored box with the
known rectangle. Tolerance: 2 screen pixels converted to source pixels.

    BROWSER=firefox uvx --with playwright --with numpy --with pillow python scripts/e2e/bbox_test.py
"""
import glob, io, json, os, sqlite3, subprocess, sys, time, urllib.request

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

S = os.environ.get("E2E_TMP", os.path.dirname(os.path.abspath(__file__)))
BROWSER = os.environ.get("BROWSER", "chromium")
PORT = 8933
BASE = f"http://127.0.0.1:{PORT}"
# (name, W, H, rect x, y, w, h)
# rectangles lie inside the central half of the frame so they stay fully visible at 2x zoom
VIDEOS = [("sq_4x3c", 320, 240, 110, 80, 60, 40),
          ("sq_16x9", 640, 360, 300, 150, 120, 80),
          ("sq_1080p", 1920, 1080, 820, 400, 260, 300)]
CONFIGS = [((1600, 1000), 1.0), ((1100, 800), 1.0), ((1600, 1000), 2.0)]
if os.environ.get("E2E_ONLY_ZOOM2"):
    CONFIGS = CONFIGS[2:]


def api(path, data=None, method=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"}, method=method)
    return json.load(urllib.request.urlopen(req))


def make_video(name, W, H, x, y, w, h):
    path = os.path.join(S, f"{name}.mp4")
    if not os.path.exists(path):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x202020:s={W}x{H}:r=25:d=2",
                        "-vf", f"drawbox=x={x}:y={y}:w={w}:h={h}:color=white:t=fill",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", path], check=True)
    return path


env = dict(os.environ, LABEL_DATABASE_URL=f"sqlite:///{S}/bbox_test.db", LABEL_UPLOAD_FOLDER=f"{S}/uploads")
if os.path.exists(f"{S}/bbox_test.db"):
    os.remove(f"{S}/bbox_test.db")
srv = subprocess.Popen(["uv", "run", "--quiet", "uvicorn", "label_software.main:app", "--port", str(PORT)],
                       cwd="/projects/helmetlab1/Label-Software", env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
failures, results = [], []
try:
    for _ in range(60):
        try:
            urllib.request.urlopen(BASE + "/api/videos"); break
        except Exception:
            time.sleep(1)
    pid = api("/api/projects", {"name": "BBox Test", "annotation_schema": {
        "event_types": ["left_hand"], "body_parts": ["left_hand"]}})["project"]["project_id"]
    conn = sqlite3.connect(f"{S}/bbox_test.db")
    for i, v in enumerate(VIDEOS, 1):
        conn.execute("INSERT INTO videos (video_id, filename, source_type, catalog_path, status, is_completed, project_id) "
                     "VALUES (?, ?, 'catalog', ?, 'pending', 0, ?)", (i, f"{v[0]}.mp4", make_video(*v), pid))
    conn.commit(); conn.close()
    for i in range(1, len(VIDEOS) + 1):
        while api(f"/api/videos/{i}/frame-info")["status"] == "building":
            time.sleep(0.5)

    with sync_playwright() as p:
        exe = glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/*/chrome"))[0] if BROWSER == "chromium" else None
        b = (p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if BROWSER == "chromium"
             else p.firefox.launch())
        for (vw, vh), zoom in CONFIGS:
            page = b.new_page(viewport={"width": vw, "height": vh})
            page.on("dialog", lambda d: (failures.append(f"dialog: {d.message}"), d.dismiss()))
            page.goto(BASE + "/")
            page.evaluate(f"() => {{ localStorage.setItem('currentProjectId','{pid}'); localStorage.setItem('annotator_name','BoxTester'); }}")
            page.reload()
            page.goto(BASE + "/#/labeling")
            for vid, (name, W, H, rx, ry, rw, rh) in enumerate(VIDEOS, 1):
                page.get_by_text(f"{name}.mp4", exact=True).click()
                page.wait_for_function(f"() => {{ const v=document.querySelector('video.video-element'); "
                                       f"return v && v.src.endsWith('/video-file/{vid}') && v.readyState >= 2; }}", timeout=120000)
                page.wait_for_timeout(500)
                if zoom != 1.0:
                    page.evaluate("""(z) => { const el=[...document.querySelectorAll('.control-panel input[type=range]')].pop();
                        const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
                        set.call(el, String(z)); el.dispatchEvent(new Event('input',{bubbles:true})); }""", zoom)
                    page.wait_for_timeout(400)
                # remove boxes from earlier configs: their green label tags would confuse the rectangle finder
                for old in api(f"/api/bbox-annotations/{vid}"):
                    api(f"/api/bbox-annotations/{old['bbox_id']}", method="DELETE")
                page.get_by_text(f"{name}.mp4", exact=True).click()   # reload the video's box list
                page.wait_for_timeout(400)
                # one-step contact flow: picking the contact label arms box drawing (no "enable" click)
                page.select_option(".annotation-panel .label-select-row select >> nth=0", "left_hand")
                page.wait_for_function("() => { const c=document.querySelector('[data-testid=bbox-canvas]'); "
                                       "return c && c.style.cursor === 'crosshair'; }", timeout=10000)
                page.wait_for_timeout(300)
                # locate the white rectangle where the user sees it (screenshot of the zoom container)
                cont = page.locator(".video-zoom-container").bounding_box()
                shot = page.screenshot(clip=cont)
                img = np.asarray(Image.open(io.BytesIO(shot)).convert("L")).astype(int)
                if os.environ.get("E2E_DEBUG"):
                    open(os.path.join(S, f"clip_{BROWSER}_{name}.png"), "wb").write(shot)
                    print("DEBUG clip", img.shape, "cont", cont, "white px", int((img > 200).sum()), "corner", img[:3, :3].tolist())
                info = api(f"/api/videos/{vid}/frame-info")
                # threshold halfway between background (0x20) and white: the edge sits at half intensity
                ys, xs = np.where(img > (0x20 + 255) / 2)
                # drop the frame-number bar (white barcode/text) at the bottom of the picture
                canvas_box = page.locator("[data-testid=bbox-canvas]").bounding_box()
                bar_top = canvas_box["y"] - cont["y"] + canvas_box["height"] * info["height"] / info["proxy_height"]
                cx0 = canvas_box["x"] - cont["x"]; cx1 = cx0 + canvas_box["width"]; cy0 = canvas_box["y"] - cont["y"]
                # only the picture area (ignore panel corners and the frame-number bar)
                keep = (ys < bar_top - 2) & (ys > cy0 + 1) & (xs > cx0 + 1) & (xs < cx1 - 2)
                # and away from the panel's anti-aliased rounded corners (matters when zoomed past the panel)
                keep &= (xs > 4) & (xs < img.shape[1] - 5) & (ys > 4) & (ys < img.shape[0] - 5)
                xs, ys = xs[keep], ys[keep]
                x0, x1 = float(cont["x"] + xs.min()), float(cont["x"] + xs.max() + 1)
                y0, y1 = float(cont["y"] + ys.min()), float(cont["y"] + ys.max() + 1)
                if os.environ.get("E2E_DEBUG"):
                    print("DEBUG", page.evaluate(f"""() => {{ const c=document.querySelector('[data-testid=bbox-canvas]');
                        const el=document.elementFromPoint({x0}+3,{y0}+3); window.__stack=document.elementsFromPoint({x0}+3,{y0}+3).map(e=>e.tagName+"."+(e.className||"")+"#z="+getComputedStyle(e).zIndex+",pos="+getComputedStyle(e).position);
                        const r=c.getBoundingClientRect(), v=document.querySelector('video.video-element'), vr=v.getBoundingClientRect();
                        return {{stack: window.__stack.slice(0,5), pt: [{x0}+3,{y0}+3], canvas: [r.x,r.y,r.width,r.height].map(Math.round), video: [vr.x,vr.y,vr.width,vr.height].map(Math.round),
                                 style: [c.style.left,c.style.top,c.style.width,c.style.height], parent: c.parentElement.className,
                                 offsetParent: v.offsetParent && v.offsetParent.className, voff: [v.offsetLeft, v.offsetTop, v.offsetWidth, v.offsetHeight],
                                 pe: c.style.pointerEvents, cursor: c.style.cursor, hit: el && (el.className||el.tagName),
                                 btn: document.querySelector('.annotation-panel .bbox-button').innerText}}; }}"""))
                    page.screenshot(path=os.path.join(S, f"dbg_{BROWSER}_{name}.png"))
                page.mouse.move(x0, y0); page.mouse.down()
                page.mouse.move((x0 + x1) / 2, (y0 + y1) / 2, steps=4)
                page.mouse.move(x1, y1, steps=4); page.mouse.up()
                page.wait_for_selector(".bbox-modal-confirm")
                page.keyboard.press("Enter")          # Enter confirms the dialog
                page.wait_for_timeout(500)
                saved = max(api(f"/api/bbox-annotations/{vid}"), key=lambda r: r["bbox_id"])
                labels = api(f"/api/annotations/{vid}")
                linked = [a for a in labels if a["annotation_id"] == saved["temporal_annotation_id"]]
                if not (len(linked) == 1 and linked[0]["label"] == "left_hand" and linked[0]["frame_index"] == saved["frame_index"]):
                    failures.append(f"{name}: contact label not saved/linked with the box: {labels}")
                if page.locator("[data-testid=bbox-canvas]").evaluate("c => c.style.cursor") == "crosshair":
                    failures.append(f"{name}: box mode still armed after saving")
                src_per_screen = info["proxy_width"] / canvas_box["width"]
                tol = 2 * src_per_screen + 0.5
                err = max(abs(saved["x"] - rx), abs(saved["y"] - ry),
                          abs(saved["x"] + saved["width"] - (rx + rw)), abs(saved["y"] + saved["height"] - (ry + rh)))
                ok = err <= tol and saved["coordinate_space"] == "source_pixels"
                results.append(ok)
                print(f"{'OK ' if ok else 'FAIL'} {BROWSER:8s} viewport={vw}x{vh} zoom={zoom} {name:9s} "
                      f"known=({rx},{ry},{rw},{rh}) saved=({saved['x']:.1f},{saved['y']:.1f},{saved['width']:.1f},"
                      f"{saved['height']:.1f}) max_err={err:.2f}px tol={tol:.2f}px")
                if not ok:
                    failures.append(name)
            page.close()
        b.close()
finally:
    srv.terminate()
print(f"{sum(results)}/{len(results)} passed", *failures, sep="\n  ")
sys.exit(1 if failures else 0)
