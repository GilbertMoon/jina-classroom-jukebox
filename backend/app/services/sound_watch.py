"""곡을 넘긴 뒤 스피커 연결이 멈추면(시간이 안 흐르면) 연결만 새로 여는 감시."""

import logging
from time import monotonic

from backend.app.database import SessionLocal
from backend.app.models import ControlAuditLog
from backend.app.services.emergency import is_emergency_stopped, playback_lock
from backend.app.services.player import PlayerError, player


logger = logging.getLogger(__name__)

# A new speaker connection can need up to two seconds before its time moves.
STALLED_SECONDS = 3
MAX_ATTEMPTS = 3


class SoundWatch:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._song: str | None = None
        self._elapsed = 0.0
        self._moved_at = 0.0
        self._attempts = 0

    def check(self, now: float) -> bool:
        """Reopen the sound when the playing song's time stands still.

        It gives up after a few attempts, because a missing speaker needs a person.
        """
        with playback_lock:
            try:
                position = player.sound_position()
            except PlayerError:
                # An unreadable sample is not evidence of stalled playback.
                self._moved_at = now
                raise
            if position is None:
                self.reset()
                return False
            song, elapsed = position
            if song != self._song or elapsed != self._elapsed:
                if song != self._song:
                    self._attempts = 0
                self._song, self._elapsed = song, elapsed
                self._moved_at = now
                return False
            if now - self._moved_at < STALLED_SECONDS or self._attempts >= MAX_ATTEMPTS:
                return False
            self._moved_at = now
            with SessionLocal() as db:
                if is_emergency_stopped(db):
                    return False
            # Count failed commands too. Only a new song or stopped playback
            # should grant another set of attempts.
            self._attempts += 1
            player.reopen_sound()
            return True


sound_watch = SoundWatch()


def run_sound_watch() -> None:
    try:
        reopened = sound_watch.check(monotonic())
    except PlayerError:
        return
    if reopened:
        logger.warning("Playback time stood still, reopened the speaker connection.")
        with SessionLocal() as db:
            db.add(ControlAuditLog(action="player.sound_reconnected"))
            db.commit()
