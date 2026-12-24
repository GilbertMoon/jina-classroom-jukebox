import pytest

from backend.app.api import song_requests


@pytest.fixture(autouse=True)
def approve_without_downloading(monkeypatch) -> None:
    """승인만 하는 테스트가 실제 YouTube에 연결하지 않게 함. 자동 받기는 따로 켜서 시험."""
    monkeypatch.setattr(song_requests, "is_ytdlp_enabled", lambda: False)
