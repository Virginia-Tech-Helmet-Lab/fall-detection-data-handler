from typing import Literal

from pydantic import BaseModel


class AnnotationCreate(BaseModel):
    """Frames are authoritative (0-based source decode index); times are derived server-side."""
    video_id: int
    label: str
    frame_index: int | None = None
    start_frame: int | None = None
    end_frame: int | None = None
    annotator_name: str | None = None
    confidence: Literal["certain", "uncertain"] = "certain"
    notes: str | None = None
    fall_id: int | None = None


class BboxAnnotationCreate(BaseModel):
    """Coordinates are source-video pixels (origin top-left of the frame)."""
    video_id: int
    frame_index: int
    x: float
    y: float
    width: float
    height: float
    part_label: str
    annotator_name: str | None = None
    coordinate_space: Literal["source_pixels"] = "source_pixels"


class FallStart(BaseModel):
    video_id: int
    start_frame: int
    annotator_name: str | None = None


class FallBounds(BaseModel):
    start_frame: int | None = None
    end_frame: int | None = None


class ContactCreate(BaseModel):
    """One contact = single-frame label + tight box around the contacting body part (source-video pixels)."""
    video_id: int
    frame_index: int
    label: str
    fall_id: int | None = None
    x: float
    y: float
    width: float
    height: float
    annotator_name: str | None = None
    confidence: Literal["certain", "uncertain"] = "certain"
    notes: str | None = None


class ProjectCreate(BaseModel):
    name: str
    description: str | None = None
    deadline: str | None = None
    annotation_schema: dict | None = None
    normalization_settings: dict | None = None


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    deadline: str | None = None
    annotation_schema: dict | None = None
    normalization_settings: dict | None = None
    quality_threshold: float | None = None
    status: str | None = None


class AssignVideosRequest(BaseModel):
    video_ids: list[int]


class VideoMetaUpdate(BaseModel):
    notes: str | None = None
    flagged: bool | None = None


class StatusUpdateRequest(BaseModel):
    status: str


class ExportRequest(BaseModel):
    format: str = "json"
    options: dict = {}


class MLDatasetRequest(BaseModel):
    mlOptions: dict = {}


class CatalogImportRequest(BaseModel):
    dataset_id: int
    project_id: int
    video_paths: list[str] = []
    import_all: bool = False
    extract_metadata: bool = False
    allow_pose_overlay: bool = False


class CatalogPublishRequest(BaseModel):
    version: str | None = None
