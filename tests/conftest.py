"""
The clock reads config/ and writes cache/ relative to the working directory,
some of it at import time. So before importing anything from lib, move into a
throwaway directory with dummy keys: tests never see real keys or tokens.
"""
import json
import os
import shutil
import socketserver
import sys
import tempfile
import time
from pathlib import Path

import pytest
import requests

REPO = Path(__file__).resolve().parent.parent
WORKDIR = Path(tempfile.mkdtemp(prefix="epaper-clock-tests-"))

sys.path.insert(0, str(REPO))
(WORKDIR / "config").mkdir()
shutil.copy(REPO / "config/display_settings.json", WORKDIR / "config")
(WORKDIR / "config/keys.json").write_text(json.dumps({
    "spot_client_id_me": "id", "spot_client_secret_me": "secret",
    "spot_client_id_you": "id", "spot_client_secret_you": "secret",
    "ow_key": "DUMMY_OW_KEY",
}))
for name in ("Icons", "ePaperFonts"):
    (WORKDIR / name).symlink_to(REPO / name)
os.chdir(WORKDIR)

SCOPE = "user-read-private user-read-recently-played user-read-playback-state user-read-currently-playing"


def pytest_unconfigure():
    os.chdir(REPO)
    shutil.rmtree(WORKDIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Fail every request unless a test replaces it, and skip retry sleeps."""
    def refuse(*args, **kwargs):
        raise requests.exceptions.ConnectionError("network is off in tests")
    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr("lib.spotify_user.time.sleep", lambda seconds: None)
    monkeypatch.setattr(socketserver.BaseServer.serve_forever, "__defaults__", (0.01,))  # so servers stop quickly
    shutil.rmtree("cache", ignore_errors=True)
    os.makedirs("cache")


@pytest.fixture
def save_token():
    """Writes a cached Spotify token, optionally as a brand new authorization."""
    def save(expires_in=3600, authorized_at=None):
        Path("cache/.authcache1").write_text(json.dumps({
            "access_token": "access", "refresh_token": "refresh", "token_type": "Bearer",
            "expires_in": 3600, "expires_at": int(time.time()) + expires_in, "scope": SCOPE,
        }))
        if authorized_at is not None:
            Path("cache/.authcache1.meta.json").write_text(json.dumps({"refresh_token_obtained_at": authorized_at}))
    return save
