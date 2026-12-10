import csv
import io
import json
import sqlite3
import time

import cv2
import pytest
from sqlalchemy import create_engine, text


def test_migration_relaxes_not_null_and_keeps_rows(tmp_root):
    from label_software.database import init_db

    db_file = tmp_root / "legacy.db"
    conn = sqlite3.connect(db_file)
    conn.executescript("""
        CREATE TABLE temporal_annotations (
            annotation_id INTEGER NOT NULL, video_id INTEGER NOT NULL,
            start_time FLOAT NOT NULL, end_time FLOAT NOT NULL,
            start_frame INTEGER NOT NULL, end_frame INTEGER NOT NULL,
            label VARCHAR(50) NOT NULL, annotator_name VARCHAR(100), created_at DATETIME,
            PRIMARY KEY (annotation_id));
        INSERT INTO temporal_annotations VALUES (7, 1, 1.0, 2.0, 15, 30, 'Fall', 'A', NULL);
    """)
    conn.close()

    url = f"sqlite:///{db_file}"
    init_db(url)
    eng = create_engine(url)
    with eng.connect() as c:
        info = {r[1]: r[3] for r in c.execute(text("PRAGMA table_info(temporal_annotations)"))}
        rows = list(c.execute(text("SELECT annotation_id, start_frame, label FROM temporal_annotations")))
    assert info["start_time"] == 0 and info["end_frame"] == 0
    assert {"frame_index", "confidence", "notes", "fps"} <= set(info)
    assert rows == [(7, 15, "Fall")]
    assert list(tmp_root.glob("legacy.db.pre-migration-*")), "backup not written"
    init_db(url)  # idempotent


def test_proxy_is_frame_exact(synthetic_video):
    from label_software.services.proxy import build_proxy, proxy_paths, read_barcode

    meta = build_proxy(synthetic_video)
    n_src = 0
    cap = cv2.VideoCapture(synthetic_video)
    while cap.read()[0]:
        n_src += 1
    assert meta["n_frames"] == n_src == 60
    assert meta["fps_rational"] == "25/1"
    assert meta["proxy_width"] % 2 == 0 and meta["proxy_height"] % 2 == 0

    mp4, _ = proxy_paths(synthetic_video)
    h, w = meta["height"], meta["width"]
    src_frames, prx_frames = [], []
    for path, out in ((synthetic_video, src_frames), (mp4, prx_frames)):
        cap = cv2.VideoCapture(path)
        while True:
            ok, f = cap.read()
            if not ok:
                break
            out.append(f)
    assert len(prx_frames) == len(src_frames) == 60
    for i, fp in enumerate(prx_frames):
        assert read_barcode(fp, h, meta["bar_height"], meta["barcode_cell"]) == i
        # testsrc changes every frame: proxy frame i must match source frame i better than its neighbours
        content = fp[:h, :w]
        scores = {j: cv2.PSNR(src_frames[j], content) for j in (i - 1, i, i + 1) if 0 <= j < 60}
        assert max(scores, key=scores.get) == i, scores


def _wait_ready(client, video_id, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        info = client.get(f"/api/videos/{video_id}/frame-info").json()
        if info["status"] == "ready":
            return info
        assert info["status"] == "building", info
        time.sleep(0.5)
    raise TimeoutError


@pytest.fixture(scope="module")
def project_with_video(client):
    pid = client.post("/api/projects", json={"name": "Impact Test"}).json()
    pid = pid.get("project_id") or pid.get("project", {}).get("project_id")
    return pid


def test_import_excludes_derived_and_blocks_overlay(client, project_with_video):
    pid = project_with_video
    r = client.post("/api/catalog/import", json={"dataset_id": 2, "project_id": pid, "import_all": True})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "pose_overlay"

    r = client.post("/api/catalog/import", json={"dataset_id": 1, "project_id": pid, "import_all": True})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == 2  # pose-yolo11/annotated_videos copy skipped

    r = client.post("/api/catalog/import", json={"dataset_id": 2, "project_id": pid, "import_all": True,
                                                 "allow_pose_overlay": True})
    assert r.status_code == 400 and "already linked" in r.json()["detail"]


def test_annotation_validation_and_times(client, project_with_video):
    videos = client.get(f"/api/videos?project_id={project_with_video}").json()["videos"]
    vid = videos[0]["video_id"]

    # labels are refused until frame info exists
    r = client.post("/api/annotations", json={"video_id": vid, "label": "left_hand", "frame_index": 3,
                                              "annotator_name": "A"})
    assert r.status_code == 409

    info = _wait_ready(client, vid)
    assert info["n_frames"] == 60 and info["fps"] == 25.0
    assert client.get(f"/api/video-file/{vid}").status_code == 200

    ok = client.post("/api/annotations", json={"video_id": vid, "label": "left_hand", "frame_index": 50,
                                               "annotator_name": "A", "confidence": "uncertain",
                                               "notes": "occluded by chair"})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["frame_index"] == 50 and body["start_time"] == pytest.approx(2.0) and body["fps"] == 25.0
    assert body["confidence"] == "uncertain" and body["start_frame"] is None

    rng = client.post("/api/annotations", json={"video_id": vid, "label": "Fall", "start_frame": 40,
                                                "end_frame": 55, "annotator_name": "A"})
    assert rng.status_code == 200 and rng.json()["end_time"] == pytest.approx(2.2)

    bad = [
        {"frame_index": 60, "annotator_name": "A"},                        # out of range
        {"frame_index": -1, "annotator_name": "A"},
        {"frame_index": 5},                                                 # no annotator
        {"frame_index": 5, "annotator_name": "  "},
        {"start_frame": 30, "end_frame": 20, "annotator_name": "A"},       # reversed
        {"frame_index": 5, "start_frame": 1, "end_frame": 2, "annotator_name": "A"},  # ambiguous
        {"frame_index": 5, "annotator_name": "A", "confidence": "maybe"},  # bad enum
    ]
    for extra in bad:
        r = client.post("/api/annotations", json={"video_id": vid, "label": "x", **extra})
        assert r.status_code in (400, 422), (extra, r.status_code, r.text)


def test_export_csv_and_json_keep_frames(client, project_with_video):
    opts = {"project_id": project_with_video, "onlyConfirmed": False}
    r = client.post("/api/export", json={"format": "csv", "options": opts})
    rows = list(csv.DictReader(io.StringIO(r.text)))
    single = [row for row in rows if row["label"] == "left_hand"][0]
    assert single["frame_index"] == "50" and single["confidence"] == "uncertain" and single["n_frames"] == "60"

    j = client.post("/api/export", json={"format": "json", "options": opts}).json()
    assert j[0]["frame_index_basis"].startswith("cv2")
    assert {a["label"] for a in j[0]["temporal_annotations"]} == {"left_hand", "Fall"}


def test_publish_is_versioned_and_never_overwrites(client, project_with_video, catalog):
    p1 = client.post(f"/api/catalog/publish/{project_with_video}", json={}).json()
    p2 = client.post(f"/api/catalog/publish/{project_with_video}", json={}).json()
    assert (p1["version"], p2["version"]) == ("v1", "v2") and p1["path"] != p2["path"]
    doc = json.load(open(p2["path"]))
    assert doc["metadata"]["frame_index_basis"].startswith("cv2")
    assert doc["videos"][0]["n_frames"] == 60

    conn = sqlite3.connect(catalog)
    versions = conn.execute("SELECT version FROM annotation_versions WHERE name='Impact_Test' ORDER BY version").fetchall()
    latest = conn.execute("SELECT path, notes FROM annotations WHERE name='Impact_Test'").fetchall()
    conn.close()
    assert versions == [(1,), (2,)]
    assert len(latest) == 1 and latest[0][0] == p2["path"] and latest[0][1].startswith("v2:")


def test_bbox_validation_and_source_pixels(client, project_with_video):
    pid = project_with_video
    vid = client.get(f"/api/videos?project_id={pid}").json()["videos"][0]["video_id"]
    base = {"video_id": vid, "frame_index": 10, "x": 10, "y": 20, "width": 50, "height": 40,
            "part_label": "left_hand", "annotator_name": "A"}

    # project has no body parts yet -> refused (no implicit labels)
    r = client.post("/api/bbox-annotations", json=base)
    assert r.status_code == 400 and "not one of this project's body parts" in r.json()["detail"]

    client.put(f"/api/projects/{pid}", json={"annotation_schema": {"event_types": ["left_hand"], "body_parts": ["left_hand"]}})
    ok = client.post("/api/bbox-annotations", json=base)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["coordinate_space"] == "source_pixels" and body["x"] == 10 and body["frame_index"] == 10

    # synthetic video is 321x241 source pixels
    bad = [
        {"annotator_name": ""},
        {"part_label": "head"},
        {"frame_index": 60},
        {"x": 300, "width": 30},          # 330 > 321
        {"y": -1},
        {"width": 0},
        {"coordinate_space": "display_pixels"},
    ]
    for extra in bad:
        r = client.post("/api/bbox-annotations", json={**base, **extra})
        assert r.status_code in (400, 422), (extra, r.status_code, r.text)
    edge = client.post("/api/bbox-annotations", json={**base, "x": 0, "y": 0, "width": 321, "height": 241})
    assert edge.status_code == 200, edge.text

    listed = client.get(f"/api/bbox-annotations/{vid}").json()
    assert {b["coordinate_space"] for b in listed} == {"source_pixels"}
    d = client.delete(f"/api/bbox-annotations/{body['bbox_id']}")
    assert d.status_code == 200
    assert body["bbox_id"] not in {b["bbox_id"] for b in client.get(f"/api/bbox-annotations/{vid}").json()}

    rows = list(csv.DictReader(io.StringIO(client.post("/api/export", json={
        "format": "csv", "options": {"project_id": pid, "onlyConfirmed": False}}).text)))
    assert any(r["annotation_type"] == "bounding_box" and r["coordinate_space"] == "source_pixels" for r in rows)


def test_contact_is_atomic_label_plus_box(client, project_with_video):
    pid = project_with_video
    vid = client.get(f"/api/videos?project_id={pid}").json()["videos"][0]["video_id"]
    client.put(f"/api/projects/{pid}", json={"annotation_schema": {
        "event_types": ["right_knee", "Fall"], "body_parts": ["right_knee"]}})
    n_t = lambda: len(client.get(f"/api/annotations/{vid}").json())
    n_b = lambda: len(client.get(f"/api/bbox-annotations/{vid}").json())
    t0, b0 = n_t(), n_b()
    base = {"video_id": vid, "frame_index": 12, "label": "right_knee", "x": 5, "y": 6, "width": 30, "height": 20,
            "annotator_name": "A", "confidence": "uncertain", "notes": "partly occluded"}

    # fall-structured project: a contact needs a fall
    assert client.post("/api/contacts", json=base).status_code == 400
    fall = client.post("/api/falls", json={"video_id": vid, "start_frame": 5, "annotator_name": "A"}).json()
    base["fall_id"] = fall["annotation_id"]
    r = client.post("/api/contacts", json=base)
    assert r.status_code == 200, r.text
    ann, box = r.json()["annotation"], r.json()["bbox"]
    assert ann["fall_id"] == fall["annotation_id"]
    t0 += 1   # the fall itself is a temporal annotation
    assert ann["frame_index"] == box["frame_index"] == 12 and ann["label"] == box["part_label"] == "right_knee"
    assert box["temporal_annotation_id"] == ann["annotation_id"] and box["coordinate_space"] == "source_pixels"
    assert ann["confidence"] == "uncertain" and ann["notes"] == "partly occluded"
    assert (n_t(), n_b()) == (t0 + 1, b0 + 1)

    # invalid requests save nothing at all
    for extra in [{"x": 400}, {"frame_index": 999}, {"label": "Fall"}, {"label": "head"}, {"annotator_name": ""}]:
        bad = client.post("/api/contacts", json={**base, **extra})
        assert bad.status_code in (400, 422), (extra, bad.text)
    assert (n_t(), n_b()) == (t0 + 1, b0 + 1)

    # deleting the label removes its box; deleting the box removes its label
    d = client.delete(f"/api/annotations/{ann['annotation_id']}").json()
    assert d["deleted_bbox_ids"] == [box["bbox_id"]] and (n_t(), n_b()) == (t0, b0)
    r2 = client.post("/api/contacts", json=base).json()
    d2 = client.delete(f"/api/bbox-annotations/{r2['bbox']['bbox_id']}").json()
    assert d2["deleted_annotation_id"] == r2["annotation"]["annotation_id"] and (n_t(), n_b()) == (t0, b0)
    client.delete(f"/api/annotations/{fall['annotation_id']}")   # the fall itself
    assert (n_t(), n_b()) == (t0 - 1, b0)


def test_falls_structure_contacts(client, project_with_video):
    pid = project_with_video
    vids = client.get(f"/api/videos?project_id={pid}").json()["videos"]
    vid = vids[0]["video_id"]
    client.put(f"/api/projects/{pid}", json={"annotation_schema": {
        "event_types": ["right_knee", "head", "Fall", "EXCLUDE_no_fall", "EXCLUDE_contact_not_visible"],
        "body_parts": ["right_knee", "head"]}})
    A = {"annotator_name": "B"}
    box = {"x": 5, "y": 6, "width": 30, "height": 20}

    # 'Fall' can't be made as a plain range label any more
    assert client.post("/api/annotations", json={"video_id": vid, "label": "Fall", "start_frame": 1, "end_frame": 9, **A}).status_code == 400

    f1 = client.post("/api/falls", json={"video_id": vid, "start_frame": 10, **A}).json()
    # only one open fall at a time
    assert client.post("/api/falls", json={"video_id": vid, "start_frame": 40, **A}).status_code == 400
    # contacts before the fall start are refused; inside are fine
    c = {"video_id": vid, "label": "right_knee", "fall_id": f1["annotation_id"], **A, **box}
    assert client.post("/api/contacts", json={**c, "frame_index": 8}).status_code == 400
    assert client.post("/api/contacts", json={**c, "frame_index": 20}).status_code == 200
    # a no-box contact (not visible) also needs the fall
    nb = {"video_id": vid, "label": "head", "frame_index": 22, **A}
    assert client.post("/api/annotations", json=nb).status_code == 400
    assert client.post("/api/annotations", json={**nb, "fall_id": f1["annotation_id"]}).status_code == 200
    # can't end before the last contact; can after
    assert client.post(f"/api/falls/{f1['annotation_id']}/bounds", json={"end_frame": 21}).status_code == 400
    ok = client.post(f"/api/falls/{f1['annotation_id']}/bounds", json={"end_frame": 25})
    assert ok.status_code == 200 and ok.json()["end_frame"] == 25
    # contacts after the end are refused; overlapping second fall refused; later one fine
    assert client.post("/api/contacts", json={**c, "frame_index": 30}).status_code == 400
    assert client.post("/api/falls", json={"video_id": vid, "start_frame": 24, **A}).status_code == 400
    f2 = client.post("/api/falls", json={"video_id": vid, "start_frame": 40, **A})
    assert f2.status_code == 200
    # 'no fall' refused while falls exist
    assert client.post("/api/annotations", json={"video_id": vid, "label": "EXCLUDE_no_fall", "frame_index": 0, **A}).status_code == 400
    # deleting a fall removes its contacts and their boxes
    d = client.delete(f"/api/annotations/{f1['annotation_id']}").json()
    assert len(d["deleted_annotation_ids"]) == 3 and len(d["deleted_bbox_ids"]) == 1
    client.delete(f"/api/annotations/{f2.json()['annotation_id']}")
    assert [a for a in client.get(f"/api/annotations/{vid}").json() if a["annotator_name"] == "B"] == []


def test_snap_to_first_frame_of_repeated_picture(client, project_with_video):
    pid = project_with_video
    vid = [v for v in client.get(f"/api/videos?project_id={pid}").json()["videos"] if v["filename"] == "fall-02.mp4"][0]["video_id"]
    _wait_ready(client, vid)
    for _ in range(240):
        pic = client.get(f"/api/videos/{vid}/pictures").json()
        if pic["status"] == "ready":
            break
        time.sleep(0.25)
    assert pic["starts"][:5] == [0, 3, 6, 9, 12], pic["starts"][:8]
    A = {"annotator_name": "C"}
    f = client.post("/api/falls", json={"video_id": vid, "start_frame": 7, **A}).json()
    assert f["start_frame"] == 6 and f["snapped_from"] == 7
    r = client.post("/api/contacts", json={"video_id": vid, "label": "right_knee", "fall_id": f["annotation_id"],
                                           "frame_index": 14, "x": 1, "y": 1, "width": 10, "height": 10, **A}).json()
    assert r["annotation"]["frame_index"] == 12 and r["annotation"]["snapped_from"] == 14 and r["bbox"]["frame_index"] == 12
    client.delete(f"/api/annotations/{f['annotation_id']}")


def test_attach_unattached_label(client, project_with_video):
    pid = project_with_video
    vid = client.get(f"/api/videos?project_id={pid}").json()["videos"][0]["video_id"]
    A = {"annotator_name": "D"}
    f = client.post("/api/falls", json={"video_id": vid, "start_frame": 30, **A}).json()
    client.post(f"/api/falls/{f['annotation_id']}/bounds", json={"end_frame": 40})
    # simulate a legacy label outside the fall (made before falls were enforced)
    from label_software import database
    from label_software.models import TemporalAnnotation
    db = database.SessionLocal()
    t = TemporalAnnotation(video_id=vid, label="head", frame_index=45, annotator_name="D", fps=25.0)
    db.add(t); db.commit(); tid = t.annotation_id; db.close()
    assert client.post(f"/api/annotations/{tid}/attach?fall_id={f['annotation_id']}", json={}).status_code == 400   # outside
    assert client.post(f"/api/falls/{f['annotation_id']}/bounds", json={"end_frame": 50}).status_code == 200
    r = client.post(f"/api/annotations/{tid}/attach?fall_id={f['annotation_id']}", json={})
    assert r.status_code == 200 and r.json()["fall_id"] == f["annotation_id"]
    # now the fall can't shrink past it
    assert client.post(f"/api/falls/{f['annotation_id']}/bounds", json={"end_frame": 44}).status_code == 400
    client.delete(f"/api/annotations/{f['annotation_id']}")


def test_video_notes_and_flag(client, project_with_video):
    pid = project_with_video
    vid = client.get(f"/api/videos?project_id={pid}").json()["videos"][0]["video_id"]
    r = client.put(f"/api/videos/{vid}/meta", json={"notes": "  fell only to their knees — keep? ", "flagged": True})
    assert r.status_code == 200 and r.json()["flagged"] is True
    assert r.json()["notes"] == "fell only to their knees — keep?"        # trimmed

    listed = {v["video_id"]: v for v in client.get(f"/api/videos?project_id={pid}").json()["videos"]}
    assert listed[vid]["flagged"] is True and "knees" in listed[vid]["notes"]
    only = client.get(f"/api/videos?project_id={pid}&flagged=true").json()["videos"]
    assert [v["video_id"] for v in only] == [vid]
    assert vid not in [v["video_id"] for v in client.get(f"/api/videos?project_id={pid}&flagged=false").json()["videos"]]

    ex = client.post("/api/export", json={"format": "json", "options": {"project_id": pid, "onlyConfirmed": False}}).json()
    assert [v for v in ex if v["video_id"] == vid][0]["flagged"] is True

    client.put(f"/api/videos/{vid}/meta", json={"flagged": False})        # partial update keeps the note
    after = client.get(f"/api/videos?project_id={pid}").json()["videos"]
    assert [v for v in after if v["video_id"] == vid][0]["notes"].startswith("fell only")
    client.put(f"/api/videos/{vid}/meta", json={"notes": ""})
    assert [v for v in client.get(f"/api/videos?project_id={pid}").json()["videos"] if v["video_id"] == vid][0]["notes"] is None
