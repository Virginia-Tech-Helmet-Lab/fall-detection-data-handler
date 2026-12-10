"""Export routes: JSON, CSV, ML dataset."""

import io
import csv
import json
import random
import zipfile
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Video, TemporalAnnotation, BoundingBoxAnnotation
from ..schemas import ExportRequest, MLDatasetRequest
from ..services.annotation import annotation_to_dict
from ..services.proxy import FRAME_INDEX_BASIS

router = APIRouter()


@router.get("/export")
def export_annotations_get(db: Session = Depends(get_db)):
    temporal = db.query(TemporalAnnotation).all()
    bboxes = db.query(BoundingBoxAnnotation).all()
    return {
        'temporal_annotations': [{
            'annotation_id': a.annotation_id, 'video_id': a.video_id,
            'start_time': a.start_time, 'end_time': a.end_time,
            'start_frame': a.start_frame, 'end_frame': a.end_frame,
            'label': a.label, 'annotator_name': a.annotator_name, 'frame_index': a.frame_index,
        } for a in temporal],
        'bounding_box_annotations': [{
            'bbox_id': b.bbox_id, 'video_id': b.video_id,
            'frame_index': b.frame_index, 'x': b.x, 'y': b.y,
            'width': b.width, 'height': b.height,
            'part_label': b.part_label, 'annotator_name': b.annotator_name,
        } for b in bboxes],
    }


@router.get("/export/stats")
def get_export_stats(project_id: int | None = None, db: Session = Depends(get_db)):
    videos = db.query(Video)
    if project_id:
        videos = videos.filter_by(project_id=project_id)
    video_ids = [v.video_id for v in videos.with_entities(Video.video_id)]
    temporal = db.query(TemporalAnnotation).filter(TemporalAnnotation.video_id.in_(video_ids))
    bboxes = db.query(BoundingBoxAnnotation).filter(BoundingBoxAnnotation.video_id.in_(video_ids))
    return {
        'confirmedVideos': videos.filter_by(status='confirmed').count(),
        'totalVideos': len(video_ids),
        'labeledVideos': temporal.with_entities(TemporalAnnotation.video_id).distinct().count(),
        'fallEvents': temporal.filter_by(label='Fall').count(),
        'totalAnnotations': temporal.count(),
        'boundingBoxes': bboxes.count(),
    }


def _video_dict(video: Video) -> dict:
    return {
        'video_id': video.video_id, 'filename': video.filename,
        'catalog_path': video.catalog_path, 'catalog_dataset_id': video.catalog_dataset_id,
        'resolution': video.resolution, 'framerate': video.framerate,
        'n_frames': video.n_frames, 'duration': video.duration, 'status': video.status,
        'video_notes': video.notes, 'flagged': bool(video.flagged),
    }


CSV_COLUMNS = ['video_id', 'filename', 'catalog_path', 'resolution', 'framerate', 'n_frames', 'duration',
               'video_notes', 'flagged',
               'annotation_type', 'label', 'frame_index', 'start_frame', 'end_frame', 'start_time', 'end_time',
               'confidence', 'notes', 'x', 'y', 'width', 'height', 'part_label', 'coordinate_space', 'annotator_name',
               'created_at']


@router.post("/export")
def export_data(body: ExportRequest, db: Session = Depends(get_db)):
    """Export annotations. options.project_id scopes to one project (recommended);
    options.onlyConfirmed limits to review-confirmed videos."""
    video_query = db.query(Video)
    project_id = body.options.get('project_id')
    if project_id:
        video_query = video_query.filter_by(project_id=project_id)
    if body.options.get('onlyConfirmed', True):
        video_query = video_query.filter_by(status='confirmed')
    videos = video_query.order_by(Video.video_id).all()

    if body.format == 'json':
        export = []
        for video in videos:
            vd = _video_dict(video)
            vd['frame_index_basis'] = FRAME_INDEX_BASIS
            vd['temporal_annotations'] = [
                annotation_to_dict(a)
                for a in db.query(TemporalAnnotation).filter_by(video_id=video.video_id).all()
            ]
            vd['bounding_box_annotations'] = [{
                'frame_index': b.frame_index, 'x': b.x, 'y': b.y,
                'width': b.width, 'height': b.height,
                'part_label': b.part_label, 'annotator_name': b.annotator_name,
                'coordinate_space': b.coordinate_space or 'legacy_display_pixels',
                'temporal_annotation_id': b.temporal_annotation_id,
            } for b in db.query(BoundingBoxAnnotation).filter_by(video_id=video.video_id).all()]
            export.append(vd)
        return export

    elif body.format == 'csv':
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS, extrasaction='ignore')
        writer.writeheader()
        for video in videos:
            base = _video_dict(video)
            for a in db.query(TemporalAnnotation).filter_by(video_id=video.video_id).all():
                writer.writerow({**base, 'annotation_type': 'temporal', **annotation_to_dict(a)})
            for b in db.query(BoundingBoxAnnotation).filter_by(video_id=video.video_id).all():
                writer.writerow({**base, 'annotation_type': 'bounding_box', 'frame_index': b.frame_index,
                                 'x': b.x, 'y': b.y, 'width': b.width, 'height': b.height,
                                 'part_label': b.part_label, 'annotator_name': b.annotator_name,
                                 'coordinate_space': b.coordinate_space or 'legacy_display_pixels',
                                 'created_at': b.created_at.isoformat() if b.created_at else None})
        output.seek(0)
        return Response(content=output.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=export.csv"})
    else:
        raise HTTPException(501, detail=f"{body.format} format export not yet implemented")


@router.post("/export/ml-dataset")
def export_ml_dataset(body: MLDatasetRequest, db: Session = Depends(get_db)):
    ml_options = body.mlOptions
    videos = list(db.query(Video).filter_by(status='confirmed').all())
    split_ratio = ml_options.get('splitRatio', {'train': 0.7, 'val': 0.15, 'test': 0.15})

    if ml_options.get('splitStrategy', 'random') == 'random':
        random.shuffle(videos)

    n = len(videos)
    t = int(n * split_ratio['train'])
    v = int(n * split_ratio['val'])
    splits = {'train': videos[:t], 'val': videos[t:t + v], 'test': videos[t + v:]}

    dataset = {}
    for name, vids in splits.items():
        entries = []
        for video in vids:
            entries.append({
                'video_id': video.video_id, 'filename': video.filename,
                'resolution': video.resolution, 'framerate': video.framerate, 'duration': video.duration,
                'temporal_annotations': [{
                    'label': a.label, 'frame_index': a.frame_index,
                    'start_time': a.start_time, 'end_time': a.end_time,
                    'start_frame': a.start_frame, 'end_frame': a.end_frame,
                } for a in db.query(TemporalAnnotation).filter_by(video_id=video.video_id).all()],
                'bounding_box_annotations': [{
                    'frame_index': b.frame_index, 'x': b.x, 'y': b.y,
                    'width': b.width, 'height': b.height, 'part_label': b.part_label,
                } for b in db.query(BoundingBoxAnnotation).filter_by(video_id=video.video_id).all()],
            })
        dataset[name] = {'videos': entries, 'total_annotations': sum(len(e['temporal_annotations']) for e in entries)}

    if ml_options.get('outputFormat') == 'folder':
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for name in ['train', 'val', 'test']:
                zf.writestr(f'{name}_annotations.json', json.dumps(dataset[name]['videos'], indent=2))
            zf.writestr('dataset_info.json', json.dumps({
                'dataset_name': ml_options.get('datasetName', 'FallDetectionDataset'),
                'splits': {k: len(v) for k, v in splits.items()},
                'created_at': datetime.now().isoformat(),
            }, indent=2))
        buf.seek(0)
        return Response(
            content=buf.getvalue(), media_type="application/zip",
            headers={'Content-Disposition': f'attachment; filename=ml_dataset_{datetime.now().strftime("%Y%m%d_%H%M%S")}.zip'},
        )
    else:
        return dataset
