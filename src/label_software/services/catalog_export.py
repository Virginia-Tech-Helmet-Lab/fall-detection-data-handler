"""Publish Label-Software annotations back to the Data-Catalog.

Mirrors ``data_catalog.versioning.publish_annotation``: one stable annotation name per
project, an append-only row in ``annotation_versions`` per publish, and the latest version
upserted into ``annotations``. Each version is written to its own file and never overwritten.
"""

import json
import os
import sqlite3
from datetime import datetime

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Project, Video, TemporalAnnotation, BoundingBoxAnnotation
from .annotation import annotation_to_dict
from .proxy import FRAME_INDEX_BASIS


def publish_to_catalog(db: Session, project_id: int, version: str | None = None) -> dict:
    project = db.get(Project, project_id)
    if not project:
        raise ValueError("Project not found")
    if not project.catalog_dataset_id:
        raise ValueError("Project is not linked to a catalog dataset")

    videos = db.query(Video).filter_by(project_id=project_id).order_by(Video.video_id).all()
    foreign = sorted({v.catalog_dataset_id for v in videos} - {project.catalog_dataset_id})
    if foreign:
        raise ValueError(f"Project contains videos from other catalog datasets {foreign}; "
                         "publish requires one dataset per project")

    catalog_conn = sqlite3.connect(settings.catalog_db_path)
    catalog_conn.row_factory = sqlite3.Row
    try:
        dataset = catalog_conn.execute(
            "SELECT name FROM datasets WHERE id = ?", (project.catalog_dataset_id,)
        ).fetchone()
        if not dataset:
            raise ValueError(f"Catalog dataset {project.catalog_dataset_id} not found")
        dataset_name = dataset["name"]
        storage_row = catalog_conn.execute(
            "SELECT path FROM storage_locations WHERE dataset_id = ? AND is_primary = 1",
            (project.catalog_dataset_id,),
        ).fetchone()
        dataset_path = storage_row["path"] if storage_row else os.path.join(settings.catalog_data_root, dataset_name)

        annotation_name = project.name.strip().replace(" ", "_")
        row = catalog_conn.execute(
            "SELECT MAX(version) FROM annotation_versions WHERE dataset_id = ? AND name = ?",
            (project.catalog_dataset_id, annotation_name),
        ).fetchone()
        version_num = (row[0] or 0) + 1

        annotations_dir = os.path.join(dataset_path, "annotations")
        os.makedirs(annotations_dir, exist_ok=True)
        output_path = os.path.join(annotations_dir, f"{annotation_name}_v{version_num}.json")
        while os.path.exists(output_path):  # never overwrite a previously published file
            version_num += 1
            output_path = os.path.join(annotations_dir, f"{annotation_name}_v{version_num}.json")

        annotator_names = set()
        export_data = []
        for video in videos:
            temporals = db.query(TemporalAnnotation).filter_by(video_id=video.video_id).all()
            bboxes = db.query(BoundingBoxAnnotation).filter_by(video_id=video.video_id).all()
            annotator_names.update(a.annotator_name for a in temporals if a.annotator_name)
            annotator_names.update(b.annotator_name for b in bboxes if b.annotator_name)
            export_data.append({
                "video_id": video.video_id,
                "filename": os.path.basename(video.catalog_path or video.filename),
                "catalog_path": video.catalog_path,
                "resolution": video.resolution,
                "framerate": video.framerate,
                "n_frames": video.n_frames,
                "duration": video.duration,
                "status": video.status,
                "video_notes": video.notes,
                "flagged": bool(video.flagged),
                "temporal_annotations": [annotation_to_dict(a) for a in temporals],
                "bounding_box_annotations": [{
                    "frame_index": b.frame_index,
                    "x": b.x, "y": b.y,
                    "width": b.width, "height": b.height,
                    "part_label": b.part_label,
                    "annotator_name": b.annotator_name,
                    "coordinate_space": b.coordinate_space or "legacy_display_pixels",
                    "temporal_annotation_id": b.temporal_annotation_id,
                    "created_at": b.created_at.isoformat() if b.created_at else None,
                } for b in bboxes],
            })

        total_temporal = sum(len(v["temporal_annotations"]) for v in export_data)
        total_bbox = sum(len(v["bounding_box_annotations"]) for v in export_data)
        output = {
            "metadata": {
                "dataset": dataset_name,
                "project": project.name,
                "annotation_name": annotation_name,
                "version": version_num,
                "label_note": version,
                "exported_at": datetime.utcnow().isoformat(),
                "frame_index_basis": FRAME_INDEX_BASIS,
                "time_basis": "start_time/end_time = frame / framerate (nominal container rate)",
                "annotation_schema": project.annotation_schema,
                "annotators": sorted(annotator_names),
                "video_count": len(export_data),
                "labeled_video_count": sum(1 for v in export_data if v["temporal_annotations"]),
                "temporal_annotation_count": total_temporal,
                "bbox_annotation_count": total_bbox,
            },
            "videos": export_data,
        }
        with open(output_path, "x") as f:
            json.dump(output, f, indent=2)

        ann_types = [t for t, n in (("temporal", total_temporal), ("bbox", total_bbox)) if n]
        ann_type = "+".join(ann_types) or "temporal"
        notes = (f"Label-Software project '{project.name}'"
                 + (f" ({version})" if version else "")
                 + f". Annotators: {', '.join(sorted(annotator_names)) or 'unknown'}")
        catalog_conn.execute(
            """INSERT INTO annotation_versions
               (dataset_id, name, version, annotation_type, format, path, num_annotations, created_by, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (project.catalog_dataset_id, annotation_name, version_num, ann_type, "json", output_path,
             total_temporal + total_bbox, "Label-Software", notes),
        )
        catalog_conn.execute(
            """INSERT INTO annotations (dataset_id, name, annotation_type, format, path, num_annotations, created_by, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(dataset_id, name) DO UPDATE SET
                   annotation_type=excluded.annotation_type, format=excluded.format, path=excluded.path,
                   num_annotations=excluded.num_annotations, created_by=excluded.created_by, notes=excluded.notes""",
            (project.catalog_dataset_id, annotation_name, ann_type, "json", output_path,
             total_temporal + total_bbox, "Label-Software", f"v{version_num}: {notes}"),
        )
        catalog_conn.commit()
    finally:
        catalog_conn.close()

    return {
        "success": True,
        "path": output_path,
        "version": f"v{version_num}",
        "annotation_count": total_temporal + total_bbox,
        "temporal_count": total_temporal,
        "bbox_count": total_bbox,
        "video_count": len(export_data),
    }
