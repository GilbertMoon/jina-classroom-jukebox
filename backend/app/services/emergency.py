from threading import RLock

from sqlalchemy.orm import Session

from backend.app.models.entities import SystemSetting


KEY = "emergency_playback_stop"
playback_lock = RLock()


def is_emergency_stopped(db: Session) -> bool:
    setting = db.get(SystemSetting, KEY, populate_existing=True)
    return bool(setting and setting.value_json.get("enabled"))


def set_emergency_stopped(db: Session, enabled: bool) -> None:
    db.merge(SystemSetting(key=KEY, value_json={"enabled": enabled}))
