import os
from pathlib import Path
from pydantic_settings import BaseSettings

# Repo root (…/Label-Software). Paths are anchored here, not to the cwd, so launching
# from another directory can't silently create a fresh empty database.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str = f"sqlite:///{PROJECT_ROOT / 'instance' / 'fall_detection.db'}"
    upload_folder: str = str(PROJECT_ROOT / "uploads")
    frontend_dist: str = str(PROJECT_ROOT / "frontend" / "dist")
    max_upload_size: int = 10 * 1024 * 1024 * 1024  # 10GB
    catalog_db_path: str = "/projects/helmetlab1/Data-Catalog/catalog.db"
    catalog_data_root: str = "/projects/helmetlab1/Data-Catalog/data"
    proxy_workers: int = 2

    model_config = {"env_prefix": "LABEL_"}

    @property
    def thumbnail_cache(self) -> str:
        return os.path.join(self.upload_folder, "thumbnails")

    @property
    def preview_dir(self) -> str:
        return os.path.join(self.upload_folder, "preview")

    @property
    def proxy_cache(self) -> str:
        return os.path.join(self.upload_folder, "proxies")


settings = Settings()
