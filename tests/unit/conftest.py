import pytest

from app.config import Settings
from app.seed import DEMO_PASSWORD, seed
from app.store import MemoryStore
from app.tools import login, verify_token


class Clock:
    """A fake clock so quota windows and token expiry can be tested without sleeping."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def settings():
    return Settings(model_provider="offline")


@pytest.fixture
def store():
    s = MemoryStore()
    seed(s)
    return s


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def token_for(store, settings, clock):
    """Returns a function that logs in a seeded user and gives back (token, claims)."""

    def _login(username: str, password: str = DEMO_PASSWORD):
        token = login(store, settings, username, password, clock())
        assert token is not None, f"login failed for {username}"
        return token, verify_token(token, settings, clock())

    return _login
