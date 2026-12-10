from sqlalchemy.orm import Session
from ..models import TemporalAnnotation


def annotation_to_dict(a: TemporalAnnotation) -> dict:
    return {
        "annotation_id": a.annotation_id,
        "video_id": a.video_id,
        "frame_index": a.frame_index,
        "start_time": a.start_time,
        "end_time": a.end_time,
        "start_frame": a.start_frame,
        "end_frame": a.end_frame,
        "label": a.label,
        "confidence": a.confidence,
        "notes": a.notes,
        "fps": a.fps,
        "fall_id": a.fall_id,
        "snapped_from": a.snapped_from,
        "annotator_name": a.annotator_name,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


def get_annotations(db: Session, video_id):
    annotations = db.query(TemporalAnnotation).filter_by(video_id=video_id).all()
    return [annotation_to_dict(a) for a in annotations]


def save_annotation(db: Session, data, fps: float | None, annotator_name=None):
    """Persist a temporal annotation. Times are derived from frames at the video's frame
    rate (frame i spans [i/fps, (i+1)/fps)); for single-frame labels start_time = end_time = i/fps."""
    frame_index = data.get('frame_index')
    start_frame = data.get('start_frame')
    end_frame = data.get('end_frame')
    if frame_index is not None:
        start_frame = end_frame = None
        start_time = end_time = frame_index / fps if fps else None
    else:
        start_time = start_frame / fps if fps else None
        end_time = end_frame / fps if fps else None

    annotation = TemporalAnnotation(
        video_id=data.get('video_id'),
        frame_index=frame_index,
        start_time=start_time,
        end_time=end_time,
        start_frame=start_frame,
        end_frame=end_frame,
        label=data.get('label'),
        confidence=data.get('confidence'),
        notes=data.get('notes') or None,
        fps=fps,
        fall_id=data.get('fall_id'),
        snapped_from=data.get('snapped_from'),
        annotator_name=annotator_name,
    )
    db.add(annotation)
    db.commit()
    db.refresh(annotation)
    return {"status": "saved", **annotation_to_dict(annotation)}
