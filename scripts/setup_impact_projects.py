"""Create the impact-labeling projects in Label-Software from the impact-falls-master manifest.

Projects (all import from the catalog dataset impact-falls-master, in pre-registered label_order):
    Impact Contacts Main   — every labeling-set video; the primary rater labels all of them here
    Impact Contacts Pilot  — pilot_subset (protocol shake-down; relabeled in Main after the protocol is frozen)
    Impact Contacts IRR    — irr_subset, for the second rater (separate project = blind by construction)

Verifies after import that every project contains exactly the expected videos in the expected order
and that each video's frame count / rate (from its proxy) equals the manifest.

    uv run python scripts/setup_impact_projects.py --base-url http://127.0.0.1:8899
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

MASTER = Path("/projects/helmetlab1/Data-Catalog/data/impact-falls-master")
DATASET_NAME = "impact-falls-master"

EVENT_TYPES = [
    "head",
    "left_shoulder", "right_shoulder",
    "left_elbow", "right_elbow",
    "left_hand", "right_hand",
    "left_hip", "right_hip",
    "left_knee", "right_knee",
    "back", "other_contact",
    "Fall",
    "EXCLUDE_no_fall", "EXCLUDE_contact_not_visible", "EXCLUDE_other",
]
# Bounding-box labels: one box per contact, same frame/label as the contact label (added 2026-09-22).
BODY_PARTS = [e for e in EVENT_TYPES if e != "Fall" and not e.startswith("EXCLUDE")]
PROJECTS = [
    ("Impact Contacts Main", "all", "Primary labeling of every fall in impact-falls-master (one view per fall)."),
    ("Impact Contacts Pilot", "pilot_subset", "Pilot subset for protocol shake-down. Labels here are NOT final; "
                                              "the same videos are relabeled in Main after the protocol is frozen."),
    ("Impact Contacts IRR", "irr_subset", "Inter-rater reliability subset for the second rater only."),
]


def call(base, method, path, body=None):
    req = urllib.request.Request(base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path} -> {e.code}: {e.read().decode()[:500]}") from None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8899")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    manifest = json.load(open(MASTER / "manifest.json"))
    primary = sorted((r for r in manifest["rows"] if r["label_set"] == "primary"), key=lambda r: int(r["label_order"]))
    if any(r["verification"] != "PASS" for r in primary):
        sys.exit("manifest has labeling-set videos that failed verification; fix before creating projects")

    ds = [d for d in call(base, "GET", "/api/catalog/datasets") if d["name"] == DATASET_NAME]
    if len(ds) != 1:
        sys.exit(f"catalog dataset {DATASET_NAME} not found (run register_impact_master.py)")
    dataset_id = ds[0]["id"]

    existing = {p["name"]: p for p in call(base, "GET", "/api/projects?include_archived=true").get("projects", [])}
    clash = [name for name, _, _ in PROJECTS if name in existing]
    if clash:
        sys.exit(f"projects already exist: {clash} — refusing to touch them")

    record = {"created_at": datetime.now().isoformat(timespec="seconds"), "catalog_dataset_id": dataset_id,
              "manifest_built_at": manifest["built_at"], "event_types": EVENT_TYPES, "projects": {}}
    for name, subset, description in PROJECTS:
        rows = primary if subset == "all" else [r for r in primary if r[subset] in (True, "True")]
        created = call(base, "POST", "/api/projects", {
            "name": name, "description": description,
            "annotation_schema": {"event_types": EVENT_TYPES, "body_parts": BODY_PARTS},
        })
        pid = created["project"]["project_id"]
        res = call(base, "POST", "/api/catalog/import", {
            "dataset_id": dataset_id, "project_id": pid, "import_all": False,
            "video_paths": [r["master_path"] for r in rows],
        })
        if res["imported"] != len(rows) or res["skipped"] != 0:
            sys.exit(f"{name}: imported {res['imported']} / skipped {res['skipped']}, expected {len(rows)} / 0")

        videos = call(base, "GET", f"/api/videos?project_id={pid}&per_page=100000")["videos"]
        got = [v["catalog_path"] for v in videos]
        want = [r["master_path"] for r in rows]
        if got != want:
            sys.exit(f"{name}: imported videos/order differ from manifest label_order")

        mapping = {}
        for v, r in zip(videos, rows):
            info = None
            for _ in range(600):
                info = call(base, "GET", f"/api/videos/{v['video_id']}/frame-info")
                if info["status"] != "building":
                    break
                time.sleep(1)
            if info["status"] != "ready":
                sys.exit(f"{name}: video {v['video_id']} ({r['video_uid']}) proxy not ready: {info}")
            if info["n_frames"] != int(r["n_frames"]) or abs(info["fps"] - float(r["fps"])) > 1e-9:
                sys.exit(f"{name}: {r['video_uid']} frame info {info['n_frames']}@{info['fps']} "
                         f"!= manifest {r['n_frames']}@{r['fps']}")
            mapping[v["video_id"]] = r["video_uid"]
        record["projects"][name] = {"project_id": pid, "subset": subset, "n_videos": len(rows),
                                    "video_id_to_uid": mapping}
        print(f"{name}: project {pid}, {len(rows)} videos imported in label order and verified")

    out = MASTER / "labelsoftware_projects.json"
    with open(out, "w") as f:
        json.dump(record, f, indent=1)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
