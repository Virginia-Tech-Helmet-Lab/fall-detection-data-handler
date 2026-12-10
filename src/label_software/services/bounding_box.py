from sqlalchemy.orm import Session
from ..models import BoundingBoxAnnotation


def bbox_to_dict(b: BoundingBoxAnnotation) -> dict:
    return {
        'bbox_id': b.bbox_id,
        'video_id': b.video_id,
        'frame_index': b.frame_index,
        'x': b.x,
        'y': b.y,
        'width': b.width,
        'height': b.height,
        'part_label': b.part_label,
        'coordinate_space': b.coordinate_space or 'legacy_display_pixels',
        'temporal_annotation_id': b.temporal_annotation_id,
        'annotator_name': b.annotator_name,
        'created_at': b.created_at.isoformat() if b.created_at else None,
    }


def get_bbox_annotations(db: Session, video_id):
    return [bbox_to_dict(b) for b in db.query(BoundingBoxAnnotation).filter_by(video_id=video_id).all()]


def save_bbox_annotation(db: Session, data, annotator_name=None):
    bbox = BoundingBoxAnnotation(
        video_id=data.get('video_id'),
        frame_index=data.get('frame_index'),
        x=data.get('x'),
        y=data.get('y'),
        width=data.get('width'),
        height=data.get('height'),
        part_label=data.get('part_label'),
        coordinate_space=data.get('coordinate_space'),
        temporal_annotation_id=data.get('temporal_annotation_id'),
        annotator_name=annotator_name,
    )
    db.add(bbox)
    db.commit()
    db.refresh(bbox)
    return {'status': 'saved', **bbox_to_dict(bbox)}
