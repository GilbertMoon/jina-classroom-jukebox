import os
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()


DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://jukebox:jukebox@localhost:5432/jukebox"
)


def get_database_url() -> str:
    """Read the database address at runtime so tests can safely override it."""
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def get_media_root() -> Path:
    """Return the private directory used for authorized local audio files."""
    return Path(os.getenv("MEDIA_ROOT", "media")).resolve()


def get_max_media_size_bytes() -> int:
    """Convert the upload limit from megabytes to bytes."""
    return int(os.getenv("MAX_MEDIA_SIZE_MB", "50")) * 1024 * 1024


def is_ytdlp_enabled() -> bool:
    return os.getenv("YTDLP_ENABLED", "false").strip().lower() == "true"


def get_ytdlp_timeout_seconds() -> int:
    return max(30, int(os.getenv("YTDLP_TIMEOUT_SECONDS", "180")))


def is_loudnorm_enabled() -> bool:
    return os.getenv("LOUDNORM_ENABLED", "true").strip().lower() == "true"


def is_loudnorm_on_upload_enabled() -> bool:
    return os.getenv("LOUDNORM_ON_UPLOAD", "false").strip().lower() == "true"


def get_loudnorm_targets() -> tuple[float, float, float]:
    target_i = float(os.getenv("LOUDNORM_TARGET_I", "-16.0"))
    target_tp = float(os.getenv("LOUDNORM_TARGET_TP", "-1.5"))
    target_lra = float(os.getenv("LOUDNORM_TARGET_LRA", "11.0"))
    return target_i, target_tp, target_lra
