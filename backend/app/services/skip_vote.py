"""학생들이 지금 노래를 넘기는 투표. 노래가 바뀌면 표는 처음부터 다시 셉니다."""

from threading import Lock
from typing import Any
from uuid import UUID


SKIP_VOTES_NEEDED = 5


class SkipVote:
    def __init__(self) -> None:
        self._lock = Lock()
        self.reset()

    def reset(self) -> None:
        self._song: str | None = None
        self._progress = 0
        self._voters: set[UUID] = set()

    def _follow(self, song: str, progress: int) -> None:
        """Clear votes when another song, or the same song from the start, is playing."""
        if song != self._song or progress + 2 < self._progress:
            self._voters.clear()
        self._song = song
        self._progress = progress

    def observe(self, song: str, state: dict[str, Any], user_id: UUID) -> dict[str, Any]:
        with self._lock:
            self._follow(song, state["progress_seconds"])
            return self._summary(user_id)

    def set_vote(
        self, song: str, state: dict[str, Any], user_id: UUID, wants_skip: bool
    ) -> dict[str, Any]:
        with self._lock:
            self._follow(song, state["progress_seconds"])
            if wants_skip:
                self._voters.add(user_id)
            else:
                self._voters.discard(user_id)
            return self._summary(user_id)

    def _summary(self, user_id: UUID) -> dict[str, Any]:
        return {
            "votes": len(self._voters),
            "needed": SKIP_VOTES_NEEDED,
            "voted_by_me": user_id in self._voters,
        }


skip_vote = SkipVote()
