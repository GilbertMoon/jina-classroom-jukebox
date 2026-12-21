from dataclasses import asdict, dataclass
from enum import StrEnum
import os
import random
from typing import Any, Iterable, Protocol


class PlaybackState(StrEnum):
    STOPPED = "stopped"
    PLAYING = "playing"
    PAUSED = "paused"


@dataclass(frozen=True)
class Track:
    id: Any
    title: str
    artist: str
    duration_seconds: int
    media_path: str | None = None


class PlayerError(RuntimeError):
    """Base error for player backends that cannot complete a command."""


class PlayerConnectionError(PlayerError):
    """Raised when the configured player service is unavailable."""


class PlayerConfigurationError(PlayerError):
    """Raised when player paths or settings are unsafe or invalid."""


class PlayerBackend(Protocol):
    def load_playlist(self, tracks: Iterable[Track]) -> None: ...
    def status(self) -> dict[str, Any]: ...
    def play(self, position: int | None = None) -> dict[str, Any]: ...
    def set_playback_options(self, shuffle: bool, repeat_mode: str) -> dict[str, Any]: ...
    def pause(self) -> dict[str, Any]: ...
    def stop(self) -> dict[str, Any]: ...
    def next(self) -> dict[str, Any]: ...
    def previous(self) -> dict[str, Any]: ...
    def queue(self) -> list[dict[str, Any]]: ...
    def set_volume(self, volume: int) -> dict[str, Any]: ...
    def set_muted(self, muted: bool) -> dict[str, Any]: ...


class FakePlayer:
    """An in-memory player used before the Ubuntu MPD server is connected."""

    def __init__(self) -> None:
        self._demo_playlist = (
            Track(1, "Morning Compile", "AX2 Studio", 198),
            Track(2, "Campus Loop", "Jina Lab", 224),
            Track(3, "After Class", "Code & Chords", 187),
        )
        self.reset()

    def reset(self) -> None:
        self._queue_version = 0
        self._source_playlist = self._demo_playlist
        self._playlist = self._demo_playlist
        self._shuffle = False
        self._repeat_mode = "off"
        self._state = PlaybackState.STOPPED
        self._current_index = 0
        self._volume = 30
        self._muted = False
        self._progress_seconds = 0

    def load_playlist(self, tracks: Iterable[Track]) -> None:
        loaded_tracks = tuple(tracks)
        if not loaded_tracks:
            raise ValueError("At least one track is required.")
        self._source_playlist = loaded_tracks
        self._apply_order()
        self._progress_seconds = 0

    def _apply_order(self, current_track: Track | None = None) -> None:
        self._queue_version += 1
        if self._shuffle:
            remaining = list(self._source_playlist)
            if current_track in remaining:
                remaining.remove(current_track)
            random.shuffle(remaining)
            self._playlist = ((current_track,) if current_track else ()) + tuple(remaining)
            self._current_index = 0
            return
        self._playlist = self._source_playlist
        self._current_index = (
            self._source_playlist.index(current_track)
            if current_track in self._source_playlist
            else 0
        )

    def status(self) -> dict[str, Any]:
        current_track = self._playlist[self._current_index]
        if self._repeat_mode == "one":
            next_track = current_track
        elif self._current_index + 1 < len(self._playlist):
            next_track = self._playlist[self._current_index + 1]
        elif self._repeat_mode == "all":
            next_track = self._playlist[0]
        else:
            next_track = Track(None, "—", "", 0)
        return {
            "playback_state": self._state,
            "current_track": asdict(current_track),
            "next_track": asdict(next_track),
            "progress_seconds": self._progress_seconds,
            "volume": self._volume,
            "muted": self._muted,
            "connection": "demo",
            "backend": "fake",
            "shuffle": self._shuffle,
            "repeat_mode": self._repeat_mode,
            "queue_length": len(self._playlist),
            "queue_version": str(self._queue_version),
            "current_index": self._current_index,
            "next_index": self._playlist.index(next_track) if next_track.id is not None else None,
            "connected": True,
        }

    def play(self, position: int | None = None) -> dict[str, Any]:
        if position is not None:
            selected = self._source_playlist[position]
            self._apply_order(selected)
            self._progress_seconds = 0
        self._state = PlaybackState.PLAYING
        return self.status()

    def queue(self) -> list[dict[str, Any]]:
        return [asdict(track) for track in self._playlist]

    def previous(self) -> dict[str, Any]:
        if self._current_index > 0:
            self._current_index -= 1
        elif self._repeat_mode == "all":
            self._current_index = len(self._playlist) - 1
        self._progress_seconds = 0
        return self.status()

    def set_playback_options(self, shuffle: bool, repeat_mode: str) -> dict[str, Any]:
        if repeat_mode not in {"off", "all", "one"}:
            raise ValueError("repeat_mode must be off, all, or one.")
        self._repeat_mode = repeat_mode
        if self._shuffle != shuffle:
            self._shuffle = shuffle
            self._apply_order(self._playlist[self._current_index])
        return self.status()

    def pause(self) -> dict[str, Any]:
        if self._state == PlaybackState.PLAYING:
            self._state = PlaybackState.PAUSED
        return self.status()

    def stop(self) -> dict[str, Any]:
        self._state = PlaybackState.STOPPED
        self._progress_seconds = 0
        return self.status()

    def next(self) -> dict[str, Any]:
        if self._current_index + 1 < len(self._playlist):
            self._current_index += 1
        elif self._repeat_mode == "all":
            self._current_index = 0
        else:
            self._state = PlaybackState.STOPPED
        self._progress_seconds = 0
        return self.status()

    def set_volume(self, volume: int) -> dict[str, Any]:
        self._volume = volume
        if volume > 0:
            self._muted = False
        return self.status()

    def set_muted(self, muted: bool) -> dict[str, Any]:
        self._muted = muted
        return self.status()


class PlayerManager:
    """Stable facade that lets the app switch between fake and MPD backends."""

    def __init__(self) -> None:
        self.use_fake()

    @property
    def backend_name(self) -> str:
        return self._backend_name

    def use_fake(self) -> None:
        self._backend: PlayerBackend = FakePlayer()
        self._backend_name = "fake"
        self.queue_name = "모의 재생"

    def use_backend(self, backend: PlayerBackend, name: str) -> None:
        self._backend = backend
        self._backend_name = name
        self.queue_name = "재생 목록"

    def configure_from_env(self) -> None:
        backend_name = os.getenv("PLAYER_BACKEND", "fake").strip().lower()
        if backend_name == "fake":
            self.use_fake()
            return
        if backend_name == "mpd":
            from backend.app.services.mpd_player import MpdPlayer

            self.use_backend(MpdPlayer.from_env(), "mpd")
            return
        raise PlayerConfigurationError(
            "PLAYER_BACKEND must be either 'fake' or 'mpd'."
        )

    def reset(self) -> None:
        self.queue_name = "재생 목록"
        reset = getattr(self._backend, "reset", None)
        if reset is not None:
            reset()

    def load_playlist(self, tracks: Iterable[Track], name: str = "재생 목록") -> None:
        self._backend.load_playlist(tracks)
        self.queue_name = name

    def status(self) -> dict[str, Any]:
        return self._backend.status()

    def play(self, position: int | None = None) -> dict[str, Any]:
        if position is None:
            return self._backend.play()
        return self._backend.play(position)

    def previous(self) -> dict[str, Any]:
        return self._backend.previous()

    def queue(self) -> list[dict[str, Any]]:
        return self._backend.queue()

    def set_playback_options(self, shuffle: bool, repeat_mode: str) -> dict[str, Any]:
        return self._backend.set_playback_options(shuffle, repeat_mode)

    def pause(self) -> dict[str, Any]:
        return self._backend.pause()

    def stop(self) -> dict[str, Any]:
        return self._backend.stop()

    def next(self) -> dict[str, Any]:
        return self._backend.next()

    def set_volume(self, volume: int) -> dict[str, Any]:
        return self._backend.set_volume(volume)

    def set_muted(self, muted: bool) -> dict[str, Any]:
        return self._backend.set_muted(muted)


player = PlayerManager()
