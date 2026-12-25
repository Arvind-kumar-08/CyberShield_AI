from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class UploadConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_prefix='INGESTION_', extra='ignore')
    max_upload_mib: int = Field(default=25, ge=1, le=100)
    max_pdf_pages: int = Field(default=200, ge=1, le=1000)
    pdf_probe_timeout_seconds: float = Field(default=15, gt=0, le=60)

    @property
    def max_bytes(self) -> int:
        return self.max_upload_mib * 1024 * 1024

    @property
    def project_root(self) -> Path:
        return Path(__file__).resolve().parents[3]

    @property
    def storage_root(self) -> Path:
        return self.project_root / 'data' / 'knowledge_base' / 'uploads'
