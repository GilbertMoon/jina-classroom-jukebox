from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
from threading import RLock
import time
from typing import Any, Callable, Iterable, Iterator

from mpd import MPDClient, MPDError

from backend.app.services.player import (
    PlaybackState,
    PlayerConfigurationError,
    PlayerConnectionError,
    Track,
    line_priority,
)


@dataclass(frozen=True)
class MpdSettings:
    host: str
    port: int
    password: str | None
    timeout_seconds: float
    music_root: Path
    max_volume: int = 100

    def __post_init__(self) -> None:
        if not 0 <= self.max_volume <= 100:
            raise ValueError("MPD_MAX_VOLUME must be between 0 and 100.")


class MpdPlayer:
    """MPD-backed player with the same interface as the development fake."""

    def __init__(
        self,
        settings: MpdSettings,
        client_factory: Callable[[], MPDClient] = MPDClient,
    ) -> None:
        self.settings = settings
        self.client_factory = client_factory
        self._state_lock = RLock()
        self._muted = False
        self._volume_before_mute = 30
        self._loaded_tracks_by_uri: dict[str, Track] = {}

    @classmethod
    def from_env(cls) -> "MpdPlayer":
        music_root = Path(
            os.getenv("MPD_MUSIC_ROOT", os.getenv("MEDIA_ROOT", "media"))
        ).resolve()
        return cls(
            MpdSettings(
                host=os.getenv("MPD_HOST", "127.0.0.1"),
                port=int(os.getenv("MPD_PORT", "6600")),
                password=os.getenv("MPD_PASSWORD") or None,
                timeout_seconds=float(os.getenv("MPD_TIMEOUT_SECONDS", "5")),
                music_root=music_root,
                max_volume=int(os.getenv("MPD_MAX_VOLUME", "100")),
            )
        )

    @contextmanager
    def _client(self) -> Iterator[MPDClient]:
        client = self.client_factory()
        client.timeout = self.settings.timeout_seconds
        client.idletimeout = None
        connected = False
        try:
            client.connect(self.settings.host, self.settings.port)
            connected = True
            if self.settings.password:
                client.password(self.settings.password)
            yield client
        except (MPDError, OSError, ConnectionError) as exc:
            raise PlayerConnectionError("MPD server is unavailable.") from exc
        finally:
            if connected:
                try:
                    client.close()
                except (MPDError, OSError):
                    pass
                try:
                    client.disconnect()
                except (MPDError, OSError):
                    pass

    def load_playlist(self, tracks: Iterable[Track]) -> None:
        loaded_tracks = tuple(tracks)
        if not loaded_tracks:
            raise PlayerConfigurationError("At least one track is required.")
        uri_pairs = [(self._media_uri(track.media_path), track) for track in loaded_tracks]
        uris = [uri for uri, _ in uri_pairs]
        with self._client() as client:
            client.update()
            self._wait_for_database_update(client)
            client.replay_gain_mode("track")
            client.clear()
            for uri in uris:
                client.add(uri)
        with self._state_lock:
            self._loaded_tracks_by_uri = {uri: track for uri, track in uri_pairs}

    def status(self) -> dict[str, Any]:
        with self._client() as client:
            status = client.status()
            current = client.currentsong()
            playlist = client.playlistinfo()
        position = self._integer(status.get("song"), default=-1)
        repeat_mode = self._repeat_mode(status)
        shuffled = status.get("random") == "1"
        next_position = self._integer(status.get("nextsong"), default=-1)
        if repeat_mode == "one":
            next_position = position
        elif next_position < 0 and not shuffled and position >= 0:
            next_position = position + 1
            if next_position == len(playlist) and repeat_mode == "all":
                next_position = 0
        next_song = playlist[next_position] if 0 <= next_position < len(playlist) else {}
        with self._state_lock:
            muted = self._muted
            current_track = self._track_info(current, status)
            next_track = self._track_info(next_song, {})
        return {
            "playback_state": self._state(status.get("state")),
            "current_track": current_track,
            "next_track": next_track,
            "progress_seconds": self._integer(status.get("elapsed"), default=0),
            "volume": max(0, self._integer(status.get("volume"), default=0)),
            "muted": muted,
            "connection": "mpd",
            "backend": "mpd",
            "shuffle": shuffled,
            "queue_version": status.get("playlist"),
            "current_index": position if 0 <= position < len(playlist) else None,
            "next_index": next_position if next_song else None,
            "repeat_mode": repeat_mode,
            "queue_length": self._integer(status.get("playlistlength"), default=len(playlist)),
            "connected": True,
        }

    def queue(self) -> list[dict[str, Any]]:
        with self._client() as client:
            songs = client.playlistinfo()
        with self._state_lock:
            return [
                {
                    **self._track_info(song, {}),
                    "priority": self._integer(song.get("prio"), default=0),
                }
                for song in songs
            ]

    def line_up(self, tracks: list[Track], shuffle: bool) -> None:
        """Use MPD priorities, which it follows in random mode and clears as songs start.

        The songs also move right behind the current one for playback in list order.
        """
        uri_tracks = {self._media_uri(track.media_path): track for track in tracks}
        with self._client() as client:
            queued = {song["file"]: song for song in client.playlistinfo()}
            if any(uri not in queued for uri in uri_tracks):
                client.update()
                self._wait_for_database_update(client)
            for uri, song in queued.items():
                if uri not in uri_tracks and song.get("prio"):
                    client.prioid(0, song["id"])
            for rank, uri in enumerate(uri_tracks):
                song_id = queued[uri]["id"] if uri in queued else client.addid(uri)
                position = self._integer(client.playlistid(song_id)[0].get("pos"), default=0)
                current = self._integer(client.status().get("song"), default=-1)
                # Taking out a song from above the current one shifts the list up.
                client.moveid(song_id, current + rank + (0 if position < current else 1))
                client.prioid(line_priority(rank), song_id)
            client.random(1 if shuffle else 0)
        with self._state_lock:
            self._loaded_tracks_by_uri.update(uri_tracks)

    def remove(self, position: int) -> None:
        """MPD moves on by itself when the playing song goes, except while repeating one."""
        with self._client() as client:
            repeats_one = client.status().get("single") == "1"
            client.command_list_ok_begin()
            if repeats_one:
                client.single(0)
            client.delete(position)
            if repeats_one:
                client.single(1)
            client.command_list_end()

    def previous(self) -> dict[str, Any]:
        self._run_command("previous")
        return self.status()

    def play(self, position: int | None = None) -> dict[str, Any]:
        with self._client() as client:
            before = client.status()
            volume = self._integer(before.get("volume"), default=-1)
            if volume > self.settings.max_volume:
                client.setvol(self.settings.max_volume)
            if position is None:
                client.play()
            else:
                client.play(position)
            if before.get("state") == "stop" and before.get("random") == "1":
                self._put_requests_next(client)
        return self.status()

    @staticmethod
    def _put_requests_next(client: MPDClient) -> None:
        """MPD forgets the random order when it stops, which would put old songs first.

        Setting a priority again moves the song right behind the current one.
        """
        for song in client.playlistinfo():
            if song.get("prio"):
                client.prioid(0, song["id"])
                client.prioid(song["prio"], song["id"])

    def sound_position(self) -> tuple[str, float] | None:
        """Return the playing song and its exact time, or None when nothing plays."""
        with self._client() as client:
            status = client.status()
        if status.get("state") != "play":
            return None
        return status.get("songid", ""), float(status.get("elapsed", 0))

    def reopen_sound(self) -> None:
        """Open a new speaker connection, keeping the song, its time and the queue order.

        Submit the commands together to avoid gaps between network writes.
        """
        with self._client() as client:
            outputs = [
                output["outputid"]
                for output in client.outputs()
                if output.get("outputenabled") == "1"
            ]
            if not outputs:
                raise PlayerConnectionError("No enabled MPD output to reopen.")
            client.command_list_ok_begin()
            client.pause(1)
            for output in outputs:
                client.disableoutput(output)
                client.enableoutput(output)
            client.pause(0)
            client.command_list_end()

    def set_playback_options(self, shuffle: bool, repeat_mode: str) -> dict[str, Any]:
        if repeat_mode not in {"off", "all", "one"}:
            raise PlayerConfigurationError("Unsupported repeat mode.")
        with self._client() as client:
            client.random(1 if shuffle else 0)
            client.single(1 if repeat_mode == "one" else 0)
            client.repeat(1 if repeat_mode in {"all", "one"} else 0)
        return self.status()

    def pause(self) -> dict[str, Any]:
        self._run_command("pause", 1)
        return self.status()

    def stop(self) -> dict[str, Any]:
        self._run_command("stop")
        return self.status()

    def next(self) -> dict[str, Any]:
        self._run_command("next")
        return self.status()

    def set_volume(self, volume: int) -> dict[str, Any]:
        volume = max(0, min(volume, self.settings.max_volume))
        self._run_command("setvol", volume)
        with self._state_lock:
            self._muted = volume == 0
            if volume > 0:
                self._volume_before_mute = volume
        return self.status()

    def set_muted(self, muted: bool) -> dict[str, Any]:
        if muted:
            current_volume = self.status()["volume"]
            with self._state_lock:
                if current_volume > 0:
                    self._volume_before_mute = current_volume
            self._run_command("setvol", 0)
        else:
            with self._state_lock:
                restored_volume = min(
                    self._volume_before_mute, self.settings.max_volume
                )
            self._run_command("setvol", restored_volume)
        with self._state_lock:
            self._muted = muted
        return self.status()

    def _run_command(self, command: str, *args: Any) -> None:
        with self._client() as client:
            getattr(client, command)(*args)

    def _media_uri(self, media_path: str | None) -> str:
        if not media_path:
            raise PlayerConfigurationError("A playlist track has no local media path.")
        root = self.settings.music_root.resolve()
        path = Path(media_path)
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        try:
            return path.relative_to(root).as_posix()
        except ValueError as exc:
            raise PlayerConfigurationError(
                "A media file is outside MPD_MUSIC_ROOT."
            ) from exc

    def _wait_for_database_update(self, client: MPDClient) -> None:
        deadline = time.monotonic() + self.settings.timeout_seconds
        while "updating_db" in client.status():
            if time.monotonic() >= deadline:
                raise PlayerConnectionError("MPD database update timed out.")
            time.sleep(0.1)

    @staticmethod
    def _integer(value: Any, default: int) -> int:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _repeat_mode(status: dict[str, Any]) -> str:
        repeat = status.get("repeat") == "1"
        single = status.get("single") == "1"
        if repeat and single:
            return "one"
        if repeat:
            return "all"
        return "off"

    def _track_info(self, song: dict[str, Any], status: dict[str, Any]) -> dict[str, Any]:
        file_name = song.get("file", "")
        loaded = self._loaded_tracks_by_uri.get(file_name)
        duration = (
            song.get("duration")
            or song.get("time")
            or status.get("duration")
            or (loaded.duration_seconds if loaded else 0)
        )
        return {
            "id": (loaded.id if loaded else None)
            or song.get("id")
            or song.get("pos")
            or file_name,
            "title": song.get("title")
            or (loaded.title if loaded else None)
            or (Path(file_name).stem if file_name else "재생 중인 곡 없음"),
            "artist": song.get("artist")
            or (loaded.artist if loaded else None)
            or "가수 미입력",
            "duration_seconds": self._integer(duration, default=0),
            "media_path": file_name or None,
        }

    @staticmethod
    def _state(value: str | None) -> PlaybackState:
        return {
            "play": PlaybackState.PLAYING,
            "pause": PlaybackState.PAUSED,
            "stop": PlaybackState.STOPPED,
        }.get(value or "", PlaybackState.STOPPED)
