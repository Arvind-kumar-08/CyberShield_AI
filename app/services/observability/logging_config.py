"""Independent log configuration; no dotenv loading or import-time side effects."""
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Mapping
import os

DEFAULT_LOG_DIR = Path(__file__).resolve().parents[3] / "infrastructure" / "observability" / "runtime" / "logs"


def _flag(env: Mapping[str, str], key: str, default: bool = False) -> bool:
    value = env.get(key)
    if value is None:
        return default
    value = value.strip().lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean setting: {key}")


@dataclass(frozen=True)
class ObservabilityLoggingConfig:
    enabled: bool = False
    payload_enabled: bool = False
    app_env: str = "unknown"
    log_dir: Path = DEFAULT_LOG_DIR
    event_max_bytes: int = 5 * 1024 * 1024
    payload_max_bytes: int = 2 * 1024 * 1024
    backup_count: int = 2
    max_line_bytes: int = 48 * 1024
    max_payload_chars: int = 2000

    def __post_init__(self):
        if self.payload_enabled and (
            not self.enabled or self.app_env.strip().lower() not in {"local", "development", "dev"}
        ):
            raise ValueError("Payload logging requires enabled telemetry and explicit local/development APP_ENV")
        if not 1 <= self.backup_count <= 10:
            raise ValueError("backup_count must be 1-10")
        if not 256 <= self.max_line_bytes <= 48 * 1024:
            raise ValueError("max_line_bytes must be 256-49152")
        if not self.max_line_bytes <= self.event_max_bytes <= 100 * 1024 * 1024:
            raise ValueError("Invalid event rotation size")
        if not self.max_line_bytes <= self.payload_max_bytes <= 100 * 1024 * 1024:
            raise ValueError("Invalid payload rotation size")
        if not 1 <= self.max_payload_chars <= 4000:
            raise ValueError("Invalid payload character limit")

    @classmethod
    def from_env(cls, *, app_env: str, environ: Mapping[str, str] | None = None):
        """Call after configuration is loaded; caller supplies trusted app environment."""
        env = os.environ if environ is None else environ
        return cls(
            enabled=_flag(env, "OBSERVABILITY_ENABLED"),
            payload_enabled=_flag(env, "OBSERVABILITY_LOG_PAYLOADS"),
            app_env=app_env,
        )
