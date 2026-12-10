"""Annotation routes: temporal annotations, bounding boxes, and contacts (label + box together)."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
import logging

from ..database import get_db
from ..models import TemporalAnnotation, BoundingBoxAnnotation, Video
from ..schemas import AnnotationCreate, BboxAnnotationCreate, ContactCreate, FallStart, FallBounds
from ..services.annotation import annotation_to_dict, get_annotations, save_annotation
from ..services.bounding_box import bbox_to_dict, save_bbox_annotation, get_bbox_annotations as get_bboxes
from ..services import pictures
from ..config import settings
import os

logger = logging.getLogger(__name__)
router = APIRouter()


# ---------------------------------------------------------------------------
# Shared validation
# ---------------------------------------------------------------------------

def _annotator(name: str | None, what: str = "annotator_name is required (needed for inter-rater reliability)") -> str:
    annotator = (name or "").strip()
    if not annotator:
        raise HTTPException(400, detail=what)
    return annotator


def _video_with_frames(db: Session, video_id: int) -> Video:
    video = db.get(Video, video_id)
    if not video:
        raise HTTPException(404, detail="Video not found")
    # Refuse labels until the frame-accurate proxy has established the frame count/rate/size;
    # otherwise frame indices and boxes can't be validated.
    if not video.n_frames or not video.framerate or not video.resolution or "x" not in video.resolution:
        raise HTTPException(409, detail="Video frame info not established yet (open the video and wait for the proxy)")
    return video


def _check_frames(video: Video, frames: list[int]):
    if any(f < 0 or f >= video.n_frames for f in frames):
        raise HTTPException(400, detail=f"Frame out of range [0, {video.n_frames - 1}]: {frames}")


def _schema(video: Video) -> dict:
    return (video.project.annotation_schema or {}) if video.project else {}


def _check_box(video: Video, x: float, y: float, width: float, height: float):
    w, h = (int(v) for v in video.resolution.split("x"))
    eps = 1e-6
    if width <= 0 or height <= 0 or x < -eps or y < -eps or x + width > w + eps or y + height > h + eps:
        raise HTTPException(400, detail=f"box ({x}, {y}, {width}, {height}) is outside the {w}x{h} source frame")


def _is_fall_structured(video: Video) -> bool:
    """Projects whose labels include 'Fall' and contact labels: every contact must belong to a fall."""
    sch = _schema(video)
    parts = sch.get("body_parts") or []
    return "Fall" in (sch.get("event_types") or []) and any(p in (sch.get("event_types") or []) for p in parts)


def _source(video: Video) -> str:
    return video.catalog_path if video.source_type == "catalog" and video.catalog_path \
        else os.path.join(settings.upload_folder, video.filename)


def _snap(video: Video, frame: int) -> tuple[int, int | None]:
    """Move a frame back to the first frame of the (repeated) picture it shows. Capped at 0.5 s:
    a longer run means a still scene, not a repeated recording, so the frame is left alone."""
    data = pictures.read(_source(video))
    if not data or data.get("n_frames") != video.n_frames:
        return frame, None
    start = pictures.picture_start(data["starts"], frame)
    if start == frame or frame - start > max(1, round(video.framerate / 2)):
        return frame, None
    return start, frame


def _falls(db: Session, video_id: int, annotator: str, exclude_id: int | None = None):
    q = db.query(TemporalAnnotation).filter_by(video_id=video_id, label="Fall", annotator_name=annotator)
    return [f for f in q.all() if f.annotation_id != exclude_id]


def _members(db: Session, fall_id: int):
    return db.query(TemporalAnnotation).filter_by(fall_id=fall_id).all()


def _limit(db: Session, video: Video, annotator: str, start: int, exclude_id=None) -> int:
    """Last frame an open fall starting at `start` may reach: just before the next fall starts."""
    later = [f.start_frame for f in _falls(db, video.video_id, annotator, exclude_id) if f.start_frame > start]
    return (min(later) - 1) if later else video.n_frames - 1


def _effective_end(db: Session, video: Video, fall: TemporalAnnotation) -> int:
    if fall.end_frame is not None:
        return fall.end_frame
    return _limit(db, video, fall.annotator_name or "", fall.start_frame, exclude_id=fall.annotation_id)


def _check_no_overlap(db: Session, video: Video, annotator: str, start: int, end: int | None, exclude_id=None):
    my_end = end if end is not None else _limit(db, video, annotator, start, exclude_id)
    for f in _falls(db, video.video_id, annotator, exclude_id):
        f_end = _effective_end(db, video, f)
        if start <= f_end and f.start_frame <= my_end:
            raise HTTPException(400, detail=f"Overlaps fall {f.start_frame}-{f.end_frame if f.end_frame is not None else 'open'}")


def _fall_for(db: Session, video: Video, fall_id: int | None, annotator: str) -> TemporalAnnotation:
    if fall_id is None:
        raise HTTPException(400, detail="This project requires every contact to belong to a fall: start a fall first")
    fall = db.get(TemporalAnnotation, fall_id)
    if not fall or fall.label != "Fall" or fall.video_id != video.video_id:
        raise HTTPException(400, detail="fall_id does not refer to a fall in this video")
    if (fall.annotator_name or "") != annotator:
        raise HTTPException(400, detail="That fall belongs to another annotator")
    return fall


def _check_in_fall(db: Session, video: Video, fall: TemporalAnnotation, frame: int):
    end = _effective_end(db, video, fall)
    if frame < fall.start_frame or frame > end:
        shown = fall.end_frame if fall.end_frame is not None else f"open, up to {end}"
        raise HTTPException(400, detail=f"Frame {frame} is outside its fall ({fall.start_frame}-{shown})")


# ---------------------------------------------------------------------------
# Temporal annotations
# ---------------------------------------------------------------------------

@router.get("/annotations/{video_id}")
def get_video_annotations(video_id: int, db: Session = Depends(get_db)):
    return get_annotations(db, video_id)


@router.post("/annotations")
def create_annotation(body: AnnotationCreate, db: Session = Depends(get_db)):
    has_frame = body.frame_index is not None
    has_range = body.start_frame is not None and body.end_frame is not None
    if has_frame == has_range:
        raise HTTPException(400, detail="Provide either frame_index (single-frame) or start_frame + end_frame (range)")
    annotator = _annotator(body.annotator_name)
    label = body.label.strip()
    if not label:
        raise HTTPException(400, detail="label is required")
    video = _video_with_frames(db, body.video_id)
    frames = [body.frame_index] if has_frame else [body.start_frame, body.end_frame]
    _check_frames(video, frames)
    if has_range and body.start_frame > body.end_frame:
        raise HTTPException(400, detail=f"start_frame {body.start_frame} > end_frame {body.end_frame}")
    data = body.model_dump()
    data["label"] = label
    if has_frame:
        data["frame_index"], data["snapped_from"] = _snap(video, body.frame_index)
    if _is_fall_structured(video):
        parts = _schema(video).get("body_parts") or []
        if label == "Fall":
            raise HTTPException(400, detail="Create falls with POST /api/falls (start/end), not as a range label")
        if label in parts or label == "EXCLUDE_contact_not_visible":
            if not has_frame:
                raise HTTPException(400, detail=f"'{label}' is a single-frame label")
            _check_in_fall(db, video, _fall_for(db, video, body.fall_id, annotator), data["frame_index"])
        elif label == "EXCLUDE_no_fall":
            if any(_falls(db, video.video_id, annotator)):
                raise HTTPException(400, detail="This video has falls; delete them before marking 'no fall'")
            data["fall_id"] = None
    try:
        return save_annotation(db, data, fps=video.framerate, annotator_name=annotator)
    except Exception as e:
        logger.error(f"Error saving annotation: {e}", exc_info=True)
        raise HTTPException(500, detail=str(e))


@router.delete("/annotations/{annotation_id}")
def delete_annotation(annotation_id: int, db: Session = Depends(get_db)):
    """Deletes the label and any box linked to it (a contact is label + box)."""
    annotation = db.get(TemporalAnnotation, annotation_id)
    if not annotation:
        raise HTTPException(404, detail="Annotation not found")
    doomed = [annotation] + (_members(db, annotation_id) if annotation.label == "Fall" else [])
    boxes = db.query(BoundingBoxAnnotation).filter(
        BoundingBoxAnnotation.temporal_annotation_id.in_([a.annotation_id for a in doomed])).all()
    for b in boxes:
        db.delete(b)
    for a in doomed[1:]:
        db.delete(a)
    db.delete(annotation)
    db.commit()
    return {'status': 'deleted', 'deleted_bbox_ids': [b.bbox_id for b in boxes],
            'deleted_annotation_ids': [a.annotation_id for a in doomed]}


@router.post("/annotations/{annotation_id}/attach")
def attach_to_fall(annotation_id: int, fall_id: int | None = None, db: Session = Depends(get_db)):
    """Attach an unattached single-frame label to the fall that contains it."""
    a = db.get(TemporalAnnotation, annotation_id)
    if not a or a.frame_index is None or a.label == "Fall":
        raise HTTPException(404, detail="Single-frame label not found")
    video = _video_with_frames(db, a.video_id)
    fall = _fall_for(db, video, fall_id, a.annotator_name or "")
    _check_in_fall(db, video, fall, a.frame_index)
    a.fall_id = fall.annotation_id
    db.commit()
    db.refresh(a)
    return annotation_to_dict(a)


# ---------------------------------------------------------------------------
# Falls: a 'Fall' range created open (start only) and closed with an end frame
# ---------------------------------------------------------------------------

@router.post("/falls")
def start_fall(body: FallStart, db: Session = Depends(get_db)):
    annotator = _annotator(body.annotator_name)
    video = _video_with_frames(db, body.video_id)
    _check_frames(video, [body.start_frame])
    start, snapped = _snap(video, body.start_frame)
    if any(f.end_frame is None for f in _falls(db, video.video_id, annotator)):
        raise HTTPException(400, detail="Another fall in this video is still open: end it first")
    _check_no_overlap(db, video, annotator, start, None)
    f = TemporalAnnotation(video_id=video.video_id, label="Fall", start_frame=start, start_time=start / video.framerate,
                           fps=video.framerate, annotator_name=annotator, confidence="certain", snapped_from=snapped)
    db.add(f)
    db.commit()
    db.refresh(f)
    return annotation_to_dict(f)


@router.post("/falls/{fall_id}/bounds")
def set_fall_bounds(fall_id: int, body: FallBounds, db: Session = Depends(get_db)):
    """Set/adjust start and/or end. The fall must contain all of its contacts and not overlap other falls."""
    fall = db.get(TemporalAnnotation, fall_id)
    if not fall or fall.label != "Fall":
        raise HTTPException(404, detail="Fall not found")
    video = _video_with_frames(db, fall.video_id)
    start = fall.start_frame if body.start_frame is None else body.start_frame
    end = fall.end_frame if body.end_frame is None else body.end_frame
    _check_frames(video, [start] + ([end] if end is not None else []))
    if body.start_frame is not None:
        start, _ = _snap(video, start)
    if end is not None and end < start:
        raise HTTPException(400, detail=f"End {end} is before start {start}")
    member_frames = [m.frame_index for m in _members(db, fall_id) if m.frame_index is not None]
    if member_frames and (min(member_frames) < start or (end is not None and max(member_frames) > end)):
        raise HTTPException(400, detail=f"The fall must contain its contacts (frames {min(member_frames)}-{max(member_frames)})")
    _check_no_overlap(db, video, fall.annotator_name or "", start, end, exclude_id=fall_id)
    fall.start_frame, fall.end_frame = start, end
    fall.start_time = start / video.framerate
    fall.end_time = end / video.framerate if end is not None else None
    db.commit()
    db.refresh(fall)
    return annotation_to_dict(fall)


# ---------------------------------------------------------------------------
# Contacts: single-frame label + box, created atomically
# ---------------------------------------------------------------------------

@router.post("/contacts")
def create_contact(body: ContactCreate, db: Session = Depends(get_db)):
    annotator = _annotator(body.annotator_name)
    label = body.label.strip()
    video = _video_with_frames(db, body.video_id)
    schema = _schema(video)
    if label not in (schema.get("body_parts") or []) or label not in (schema.get("event_types") or []):
        raise HTTPException(400, detail=f"'{label}' is not a contact label (must be both an event type and a body part)")
    _check_frames(video, [body.frame_index])
    _check_box(video, body.x, body.y, body.width, body.height)
    frame, snapped = _snap(video, body.frame_index)   # identical picture -> its first frame
    fall_id = None
    if _is_fall_structured(video):
        fall = _fall_for(db, video, body.fall_id, annotator)
        _check_in_fall(db, video, fall, frame)
        fall_id = fall.annotation_id

    fps = video.framerate
    t = TemporalAnnotation(video_id=video.video_id, frame_index=frame,
                           start_time=frame / fps, end_time=frame / fps,
                           label=label, confidence=body.confidence, notes=(body.notes or None),
                           fps=fps, annotator_name=annotator, fall_id=fall_id, snapped_from=snapped)
    try:
        db.add(t)
        db.flush()   # assigns annotation_id inside the same transaction
        b = BoundingBoxAnnotation(video_id=video.video_id, frame_index=frame,
                                  x=body.x, y=body.y, width=body.width, height=body.height,
                                  part_label=label, coordinate_space="source_pixels",
                                  temporal_annotation_id=t.annotation_id, annotator_name=annotator)
        db.add(b)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Error saving contact: {e}", exc_info=True)
        raise HTTPException(500, detail=str(e))
    db.refresh(t)
    db.refresh(b)
    return {"status": "saved", "annotation": annotation_to_dict(t), "bbox": bbox_to_dict(b)}


# ---------------------------------------------------------------------------
# Bounding boxes
# ---------------------------------------------------------------------------

@router.post("/bbox-annotations")
def create_bbox_annotation(body: BboxAnnotationCreate, db: Session = Depends(get_db)):
    annotator = _annotator(body.annotator_name, "annotator_name is required")
    label = body.part_label.strip()
    video = _video_with_frames(db, body.video_id)
    parts = _schema(video).get("body_parts") or []
    if label not in parts:
        raise HTTPException(400, detail=f"part_label '{label}' is not one of this project's body parts: {parts}")
    if not 0 <= body.frame_index < video.n_frames:
        raise HTTPException(400, detail=f"frame_index out of range [0, {video.n_frames - 1}]")
    _check_box(video, body.x, body.y, body.width, body.height)
    try:
        data = body.model_dump()
        data["part_label"] = label
        return save_bbox_annotation(db, data, annotator_name=annotator)
    except Exception as e:
        logger.error(f"Error saving bbox annotation: {e}", exc_info=True)
        raise HTTPException(500, detail=str(e))


@router.get("/bbox-annotations/{video_id}")
def get_bbox_annotations(video_id: int, db: Session = Depends(get_db)):
    return get_bboxes(db, video_id)


def _delete_bbox(bbox_id: int, db: Session):
    """Deleting a contact's box deletes the whole contact (its label too), so they never drift apart."""
    bbox = db.get(BoundingBoxAnnotation, bbox_id)
    if not bbox:
        raise HTTPException(404, detail="Bounding box not found")
    video_id, linked = bbox.video_id, bbox.temporal_annotation_id
    db.delete(bbox)
    if linked is not None:
        t = db.get(TemporalAnnotation, linked)
        if t is not None:
            db.delete(t)
    db.commit()
    return {'status': 'success', 'bbox_id': bbox_id, 'video_id': video_id, 'deleted_annotation_id': linked}


@router.delete("/bbox-annotations/{bbox_id}")
def delete_bbox(bbox_id: int, db: Session = Depends(get_db)):
    return _delete_bbox(bbox_id, db)


# Legacy GET routes kept for older clients
@router.get("/delete-bbox/{bbox_id}")
@router.get("/remove-bbox/{bbox_id}")
def delete_bbox_get(bbox_id: int, db: Session = Depends(get_db)):
    return _delete_bbox(bbox_id, db)
