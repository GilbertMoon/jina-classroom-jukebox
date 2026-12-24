from datetime import datetime, timezone
import math
import os
from uuid import UUID
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.database import SessionLocal
from backend.app.models import PlaybackEvent, Playlist, PlaylistItem, Schedule
from backend.app.services.emergency import is_emergency_stopped, playback_lock
from backend.app.services.player import PlayerError, player
from backend.app.services.request_line import follow_with_requests, load_queue, player_track
from backend.app.services.sound_watch import run_sound_watch


class ScheduleRunner:
    """Evaluate stored schedules and control the current player time slot."""

    def __init__(self, fade_seconds: int = 5) -> None:
        self.fade_seconds = fade_seconds
        self.reset()

    def reset(self) -> None:
        self.current_schedule_id: UUID | None = None
        self.current_event_id: UUID | None = None
        self.current_playlist_id: UUID | None = None
        self.current_track_ids: tuple[UUID, ...] = ()
        self.fade_start_volume: int | None = None
        self.applied_volume: int | None = None
        self.started_playback = False

    def is_current(self, schedule_id: UUID) -> bool:
        """Return whether the given schedule owns the current time slot."""
        return self.current_schedule_id == schedule_id

    def accept_added_track(self, playlist_id: UUID, track_id: UUID) -> None:
        """Keep the slot playing when a request joins its playlist automatically.

        Without this the next tick would see a changed playlist and start it over.
        Call under playback_lock.
        """
        if self.current_schedule_id is not None and self.current_playlist_id == playlist_id:
            self.current_track_ids = (*self.current_track_ids, track_id)

    def accept_removed_track(self, track_id: UUID) -> None:
        """Keep the slot playing when a song is taken out of its playlist."""
        self.current_track_ids = tuple(
            current for current in self.current_track_ids if current != track_id
        )

    def _in_fade_window(self, schedule: Schedule, now: datetime) -> bool:
        local_now = now.astimezone(ZoneInfo(schedule.timezone))
        end = datetime.combine(local_now.date(), schedule.end_time, local_now.tzinfo)
        return 0 < (end - local_now).total_seconds() < self.fade_seconds

    def _apply_volume_change(self, schedule: Schedule, now: datetime) -> None:
        """Apply an edited schedule volume to the slot that is already playing."""
        if (
            not self.started_playback
            or schedule.volume == self.applied_volume
            or self._in_fade_window(schedule, now)
        ):
            return
        try:
            # 음소거 중에는 다음 점검으로 미뤄 음소거가 풀리지 않게 합니다.
            if player.status()["muted"]:
                return
            player.set_volume(schedule.volume)
            self.applied_volume = schedule.volume
        except PlayerError:
            return

    def _restore_volume_after_fade(self) -> None:
        """Undo the end-of-slot fade so later manual playback is audible."""
        if self.fade_start_volume is None:
            return
        try:
            player.set_volume(self.fade_start_volume)
        except PlayerError:
            return

    def _fade_if_needed(self, schedule: Schedule, now: datetime) -> None:
        local_now = now.astimezone(ZoneInfo(schedule.timezone))
        end = datetime.combine(local_now.date(), schedule.end_time, local_now.tzinfo)
        remaining = (end - local_now).total_seconds()
        if not self.started_playback or not self._in_fade_window(schedule, now):
            return
        try:
            state = player.status()
            if state["playback_state"] != "playing" or state["muted"]:
                return
            volume = state["volume"]
            if self.fade_start_volume is None:
                self.fade_start_volume = volume
            target = math.ceil(self.fade_start_volume * remaining / self.fade_seconds)
            if target < volume:
                player.set_volume(target)
        except PlayerError:
            # The next tick can try again. Slot-end handling records stop failures.
            return

    def evaluate(self, now: datetime, db: Session) -> None:
        if now.tzinfo is None:
            raise ValueError("Schedule evaluation requires a timezone-aware datetime.")
        with playback_lock:
            if is_emergency_stopped(db):
                return
            self._evaluate(now, db)

    def _evaluate(self, now: datetime, db: Session) -> None:
        schedules = db.scalars(
            select(Schedule)
            .options(
                selectinload(Schedule.playlist)
                .selectinload(Playlist.items)
                .selectinload(PlaylistItem.track)
            )
            .where(Schedule.is_enabled.is_(True))
        ).all()
        active = next(
            (schedule for schedule in schedules if self._is_active(schedule, now)),
            None,
        )

        if active is not None:
            ordered_items = sorted(active.playlist.items, key=lambda item: item.position)
            track_ids = tuple(item.track_id for item in ordered_items)
            if active.id == self.current_schedule_id and track_ids == self.current_track_ids:
                self._apply_volume_change(active, now)
                self._fade_if_needed(active, now)
                return
            self._complete_current_event(now, db)
            self.current_track_ids = track_ids
            self.current_playlist_id = active.playlist_id
            self.fade_start_volume = None
            self.started_playback = False
            try:
                loaded = load_queue(
                    db,
                    [player_track(item.track) for item in ordered_items],
                    active.playlist.name,
                    now=now,
                )
                if is_emergency_stopped(db):
                    return
                player.set_volume(active.volume)
                player.play(loaded.position)
                follow_with_requests(db, loaded)
                self.applied_volume = active.volume
                self.started_playback = True
            except PlayerError as exc:
                failed_event = PlaybackEvent(
                    track_id=ordered_items[0].track.id,
                    schedule_id=active.id,
                    started_at=now.astimezone(timezone.utc),
                    ended_at=now.astimezone(timezone.utc),
                    result="FAILED",
                    error_code=type(exc).__name__,
                )
                db.add(failed_event)
                db.commit()
                self.current_schedule_id = active.id
                self.current_event_id = failed_event.id
                return
            event = PlaybackEvent(
                track_id=UUID(loaded.first.id),
                schedule_id=active.id,
                started_at=now.astimezone(timezone.utc),
                result="RUNNING",
            )
            db.add(event)
            db.commit()
            self.current_schedule_id = active.id
            self.current_event_id = event.id
            self._fade_if_needed(active, now)
        elif active is None and self.current_schedule_id is not None:
            try:
                player.stop()
                self._complete_current_event(now, db)
            except PlayerError as exc:
                self._complete_current_event(
                    now, db, result="FAILED", error_code=type(exc).__name__
                )
            self._restore_volume_after_fade()
            self.reset()

    def _complete_current_event(
        self,
        now: datetime,
        db: Session,
        result: str = "COMPLETED",
        error_code: str | None = None,
    ) -> None:
        event = (
            db.get(PlaybackEvent, self.current_event_id)
            if self.current_event_id is not None
            else None
        )
        if event is not None and event.ended_at is None:
            event.ended_at = now.astimezone(timezone.utc)
            event.result = result
            event.error_code = error_code
            db.commit()

    @staticmethod
    def _is_active(schedule: Schedule, now: datetime) -> bool:
        local_now = now.astimezone(ZoneInfo(schedule.timezone))
        local_time = local_now.time().replace(tzinfo=None)
        return (
            schedule.playlist.is_active
            and bool(schedule.playlist.items)
            and local_now.weekday() in schedule.weekdays
            and schedule.start_time <= local_time < schedule.end_time
        )


schedule_runner = ScheduleRunner()
job_scheduler = AsyncIOScheduler(timezone=ZoneInfo("Asia/Seoul"))


def run_schedule_tick() -> None:
    with SessionLocal() as db:
        schedule_runner.evaluate(datetime.now(timezone.utc), db)


def start_schedule_service() -> None:
    # Imported here because the cleanup itself uses schedule_runner.
    from backend.app.services.nightly_cleanup import run_nightly_cleanup

    if job_scheduler.running:
        return
    interval = max(1, int(os.getenv("SCHEDULER_INTERVAL_SECONDS", "1")))
    job_scheduler.add_job(
        run_schedule_tick,
        "interval",
        seconds=interval,
        id="jukebox-schedule-evaluator",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        next_run_time=datetime.now(timezone.utc),
    )
    job_scheduler.add_job(
        run_sound_watch,
        "interval",
        seconds=1,
        id="jukebox-sound-watch",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    # Checked every minute, so a server that was off at midnight catches up.
    job_scheduler.add_job(
        run_nightly_cleanup,
        "cron",
        minute="*",
        id="jukebox-nightly-cleanup",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=30,
    )
    job_scheduler.start()


def stop_schedule_service() -> None:
    if job_scheduler.running:
        job_scheduler.shutdown(wait=False)
