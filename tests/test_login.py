"""Logging back in from a phone: the relay page, the login server and the screen."""
import http.client
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from PIL import ImageChops

from lib import spotify_reauth
from lib.clock import Clock
from lib.display_settings import DEFAULT_REAUTH_PAGE, display_settings
from lib.draw import Draw
from lib.spotify_reauth import LoginServer, is_local
from tests.conftest import REPO, SCOPE

FORECAST = {hour: {"temp": 60, "desc_icon_id": "01d"} for hour in ("4PM", "7PM", "10PM", "1AM")}
LEFT, RIGHT = (0, 0, 199, 224), (202, 0, 400, 224)
LAN_URL = "http://192.168.1.50:8080/"

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")


@pytest.fixture(autouse=True)
def any_free_port(monkeypatch):
    monkeypatch.setattr(spotify_reauth, "PORT", 0)
    monkeypatch.setattr(spotify_reauth, "get_lan_ip", lambda: "192.168.1.50")


@pytest.fixture
def spotify(monkeypatch):
    """Stands in for Spotify's token endpoint. Set .status to make it refuse."""
    fake = MagicMock(status=200, requests=[])

    def request(self, method, url, data=None, **kwargs):
        if url != "https://accounts.spotify.com/api/token":
            raise requests.exceptions.ConnectionError("only Spotify logins are faked")
        fake.requests.append(data)
        response = requests.Response()
        response.status_code = fake.status
        response._content = json.dumps({
            "access_token": "new", "refresh_token": "new-refresh", "token_type": "Bearer",
            "expires_in": 3600, "scope": SCOPE,
        } if fake.status == 200 else {"error": "invalid_grant"}).encode()
        return response
    monkeypatch.setattr(requests.Session, "request", request)
    return fake


@pytest.fixture
def server():
    server = LoginServer("Me", main_user=True, on_success=MagicMock())
    yield server
    server.stop()


@pytest.fixture
def make_clock(monkeypatch, save_token):
    """Builds clocks whose users are logged out, and stops their servers afterwards."""
    clocks = []

    def make(single_user=True, logged_out=(1,), **settings):
        monkeypatch.setattr(display_settings, "single_user", single_user)
        for name, value in settings.items():
            monkeypatch.setattr(display_settings, name, value)
        save_token(authorized_at=time.time() - 181 * 86400)
        shutil.copy("cache/.authcache1", "cache/.authcache2")
        clock = Clock()
        clock.weather = MagicMock()
        clock.weather.get_current_temperature_info.return_value = (64, 71, 55)
        clock.weather.get_four_hour_forecast.return_value = FORECAST
        monkeypatch.setattr("lib.clock.is_dark_out", lambda sunset: False)
        for number, user in enumerate(clock.users, 1):
            user.login.needs_reauth = number in logged_out
            user.get_spotipy_info = lambda: ("Song", "Artist", "is listening to", "album", "Album", None, "Album")
        clocks.append(clock)
        return clock
    yield make
    for clock in clocks:
        if clock.logins.server:
            clock.logins.server.stop()


def get(port, path, host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", path, headers={"Host": host} if host else {})
    response = connection.getresponse()
    body = response.read().decode()
    connection.close()
    return response, body


def state_from(response):
    return parse_qs(urlparse(response.getheader("Location")).query)["state"][0]


def relay(search):
    """Runs the real relay page script and returns where it would send the phone."""
    script = f"console.log(JSON.stringify(require({json.dumps(str(REPO / 'docs/relay.js'))}).clockUrl(process.argv[1])))"
    result = subprocess.run(["node", "-e", script, search], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(result.stdout)


def shows_code(image, box):
    """Whether half the screen holds a black-on-white QR code, by its white margin and corner marker."""
    x, y = box[0] + 17, 35
    if box == RIGHT:
        x = 219
    image = image.convert("L")
    margin = image.crop((x, y, x + 165, y + 20))
    marker = [image.getpixel((x + 20 + i * 5 + 2, y + 20 + 3 * 5 + 2)) for i in range(7)]
    return margin.getextrema() == (255, 255) and marker == [0, 255, 0, 0, 0, 255, 0]


# ---- Relay page ----

@needs_node
def test_relay_forwards_the_login_to_the_clock():
    target = urlparse(relay("?code=a%2Bb&state=192.168.1.50:8080~abc_-1"))
    assert (target.scheme, target.netloc, target.path) == ("http", "192.168.1.50:8080", "/callback")
    assert parse_qs(target.query) == {"code": ["a+b"], "state": ["192.168.1.50:8080~abc_-1"]}


@needs_node
def test_relay_forwards_a_cancelled_login():
    assert "error=access_denied" in relay("?error=access_denied&state=10.0.0.2:8080~abc")


@needs_node
@pytest.mark.parametrize("state", [
    "evil.example:80~abc", "8.8.8.8:80~abc", "192.168.1.50@evil.example:80~abc", "192.168.1.50:80/x~abc",
    "192.168.1.999:80~abc", "172.32.0.1:80~abc", "192.168.1.50:99999~abc", "192.168.1.50:8080", "",
])
def test_relay_only_forwards_to_a_clock(state):
    assert relay(f"?code=abc&state={state}") is None


@needs_node
@pytest.mark.parametrize("ip", ["10.1.2.3", "127.0.0.1", "172.16.0.1", "172.31.9.9", "192.168.0.1", "172.15.0.1", "100.64.0.1", "1.1.1.1"])
def test_relay_and_server_agree_on_local_addresses(ip):
    assert is_local(ip) == (relay(f"?code=abc&state={ip}:8080~abc") is not None)


def test_relay_page_is_self_contained():
    """Login codes are in this page's URL, so it must not load anything from elsewhere."""
    page = (REPO / "docs/index.html").read_text()
    files = re.findall(r'src(?:set)?="([^"]+)"', page) + re.findall(r"url\(([^)]+)\)", page)
    assert "relay.js" in files
    for file in files:
        assert (REPO / "docs" / file).is_file(), file
    assert "default-src 'none'" in page


def test_project_page_songs_exist():
    songs = json.loads((REPO / "docs/songs.js").read_text(encoding="utf-8").split("SONGS = ")[1].rstrip(";\n"))
    assert songs and len({song["alt"] for song in songs}) == len(songs)
    for song in songs:
        assert (REPO / "docs" / song["src"]).is_file(), song["src"]


# ---- Login server ----

def test_scan_redirects_to_spotify(server):
    response, _ = get(server.port, "/", host="192.168.1.50:8080")
    url = urlparse(response.getheader("Location"))
    query = parse_qs(url.query)
    assert response.status == 302
    assert url.netloc == "accounts.spotify.com"
    assert query["redirect_uri"] == [DEFAULT_REAUTH_PAGE]
    assert query["show_dialog"] == ["True"]
    assert query["state"][0].startswith("192.168.1.50:8080~")
    assert "secret" not in url.query


def test_scan_rejects_other_hostnames(server):
    assert get(server.port, "/", host="evil.example:8080")[0].status == 400


@needs_node
def test_whole_login(server, spotify):
    host = f"127.0.0.1:{server.port}"
    scan, _ = get(server.port, "/", host=host)
    target = urlparse(relay(f"?code=the-code&state={state_from(scan)}"))
    assert target.netloc == host

    response, body = get(target.port, f"{target.path}?{target.query}")
    assert response.status == 200 and "logged in" in body
    assert spotify.requests[0]["code"] == "the-code"
    assert spotify.requests[0]["redirect_uri"] == DEFAULT_REAUTH_PAGE
    assert json.loads(Path("cache/.authcache1").read_text())["refresh_token"] == "new-refresh"
    server.on_success.assert_called_once()


def test_callback_needs_the_right_state(server, spotify):
    for state in ("", "&state=127.0.0.1:1~wrong", "&state=%C3%A9"):
        assert get(server.port, f"/callback?code=x{state}")[0].status == 403
    assert spotify.requests == []


def test_failed_logins_can_be_retried(server, spotify):
    state = f"state=127.0.0.1:1~{server.nonce}"
    assert get(server.port, f"/callback?error=access_denied&{state}")[0].status == 400
    spotify.status = 400
    assert get(server.port, f"/callback?code=bad&{state}")[0].status == 502
    server.on_success.assert_not_called()
    spotify.status = 200
    assert get(server.port, f"/callback?code=good&{state}")[0].status == 200


def test_network_failure_is_reported(server):
    assert get(server.port, f"/callback?code=x&state=a~{server.nonce}")[0].status == 502


def test_reloading_the_finished_page_still_says_logged_in(server, spotify):
    path = f"/callback?code=x&state=a~{server.nonce}"
    assert [get(server.port, path)[0].status for _ in range(2)] == [200, 200]
    assert len(spotify.requests) == 1


def test_error_text_is_not_echoed(server):
    _, body = get(server.port, f"/callback?error=<script>&state=a~{server.nonce}")
    assert "<script>" not in body


def test_idle_connection_does_not_block_a_login(server):
    with socket.create_connection(("127.0.0.1", server.port)):
        assert get(server.port, "/", host="127.0.0.1:8080")[0].status == 302


def test_uses_the_next_port_when_one_is_taken(monkeypatch):
    with socket.create_server(("0.0.0.0", 0)) as taken:
        port = taken.getsockname()[1]
        monkeypatch.setattr(spotify_reauth, "PORT", port)
        server = LoginServer("Me", main_user=True)
        try:
            assert port < server.port < port + spotify_reauth.PORTS_TO_TRY
            assert server.url() == f"http://192.168.1.50:{server.port}/"
            assert get(server.port, "/", host=f"192.168.1.50:{server.port}")[0].status == 302
        finally:
            server.stop()


def test_gives_up_when_every_port_is_taken(monkeypatch):
    with socket.create_server(("0.0.0.0", 0)) as taken:
        monkeypatch.setattr(spotify_reauth, "PORT", taken.getsockname()[1])
        monkeypatch.setattr(spotify_reauth, "PORTS_TO_TRY", 1)
        with pytest.raises(OSError):
            LoginServer("Me", main_user=True)


def test_second_user_has_their_own_token(spotify):
    server = LoginServer("You", main_user=False)
    try:
        get(server.port, f"/callback?code=x&state=a~{server.nonce}")
    finally:
        server.stop()
    assert Path("cache/.authcache2").exists() and not Path("cache/.authcache1").exists()


def test_first_login_does_not_prompt_in_the_terminal(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *args: pytest.fail("prompted"))
    LoginServer("Me", main_user=True).stop()


# ---- Clock ----

def test_clock_logs_back_in(make_clock, spotify):
    clock = make_clock()
    clock.build_image()
    server = clock.logins.server
    get(server.port, f"/callback?code=x&state=a~{server.nonce}")

    started = time.monotonic()
    assert clock.pause(30) is True
    assert time.monotonic() - started < 5
    clock.build_image()
    assert clock.logins.server is None
    assert clock.users[0].login.token == "new"
    assert clock.logins.logged_out == []


def test_clock_with_no_saved_login_shows_a_code(monkeypatch, spotify):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(display_settings, "always_dark_mode", False)
    clock = Clock()
    statuses = []
    original = clock.image_obj.draw_user_time_ago
    monkeypatch.setattr(clock.image_obj, "draw_user_time_ago", lambda text, *args: (statuses.append(text), original(text, *args)))
    clock.build_image()
    try:
        assert shows_code(clock.image_obj.get_image_obj(), LEFT)
        assert statuses == ["not logged in"]
        get(clock.logins.server.port, f"/callback?code=x&state=a~{clock.logins.server.nonce}")
        clock.build_image()
        assert clock.logins.logged_out == [] and clock.users[0].login.token == "new"
    finally:
        if clock.logins.server:
            clock.logins.server.stop()


def test_pause_without_a_login():
    clock = Clock()
    assert clock.pause(0.01) is False
    assert clock.pause(-5) is False


def test_users_log_in_one_at_a_time(make_clock, spotify):
    clock = make_clock(single_user=False, logged_out=(1, 2), always_dark_mode=False)
    clock.build_image()
    image = clock.image_obj.get_image_obj()
    assert shows_code(image, LEFT) and not shows_code(image, RIGHT)

    get(clock.logins.server.port, f"/callback?code=x&state=a~{clock.logins.server.nonce}")
    clock.build_image()
    image = clock.image_obj.get_image_obj()
    assert shows_code(image, RIGHT) and not shows_code(image, LEFT)
    assert clock.logins.server.main_user is False


def test_busy_port_keeps_the_clock_running(make_clock, monkeypatch):
    monkeypatch.setattr("lib.logins.LoginServer", MagicMock(side_effect=OSError("in use")))
    clock = make_clock()
    clock.build_image()
    assert not shows_code(clock.image_obj.get_image_obj(), LEFT)


def test_expiry_countdown_still_shows_for_the_other_user(make_clock):
    clock = make_clock(single_user=False, logged_out=(1,))
    assert clock.logins.expiry_warning_days() is None
    clock.users[1].login.obtained_at = time.time() - 175.5 * 86400
    assert clock.logins.expiry_warning_days() == 4


# ---- Screen ----

@pytest.mark.parametrize("dark", [True, False])
@pytest.mark.parametrize("art_right", [True, False])
def test_single_user_keeps_the_forecast(make_clock, dark, art_right):
    clock = make_clock(always_dark_mode=dark, album_art_right_side=art_right, detailed_weather_forecast=True)
    clock.build_image()
    image = clock.image_obj.get_image_obj()
    code_half, weather_half = (LEFT, RIGHT) if art_right else (RIGHT, LEFT)
    assert shows_code(image, code_half)

    expected = Draw()
    expected.draw_detailed_weather_border()
    expected.draw_forecast_title()
    expected.draw_detailed_weather_information(FORECAST)
    if dark:
        expected.dark_mode_flip()
    difference = ImageChops.difference(image.convert("L").crop(weather_half), expected.get_image_obj().convert("L").crop(weather_half))
    assert difference.getbbox() is None


def test_single_user_without_the_forecast_shows_placeholder_art(make_clock):
    clock = make_clock(detailed_weather_forecast=False, always_dark_mode=False)
    clock.build_image()
    image = clock.image_obj.get_image_obj().convert("L")
    assert shows_code(image, LEFT)
    assert image.crop(RIGHT).getextrema()[0] < 255
    clock.weather.get_four_hour_forecast.assert_not_called()


@pytest.mark.parametrize("logged_out, code_half, music_half", [(1, LEFT, RIGHT), (2, RIGHT, LEFT)])
def test_other_user_keeps_their_music(make_clock, logged_out, code_half, music_half):
    clock = make_clock(single_user=False, logged_out=(logged_out,))
    clock.build_image()
    with_code = clock.image_obj.get_image_obj().convert("L")
    clock.logins.logged_out, clock.users[0].login.needs_reauth, clock.users[1].login.needs_reauth = [], False, False
    clock.image_obj.clear_image()
    clock.build_image()
    normal = clock.image_obj.get_image_obj().convert("L")
    assert shows_code(with_code, code_half)
    assert ImageChops.difference(with_code.crop(music_half), normal.crop(music_half)).getbbox() is None


@pytest.mark.parametrize("mode", ["L", "1"])
@pytest.mark.parametrize("dark", [True, False])
def test_code_is_dark_on_light(mode, dark):
    draw = Draw()
    draw.image_mode = mode
    draw.clear_image()
    draw.draw_login_code("Me", LAN_URL, False, dark)
    if dark:
        draw.dark_mode_flip()
    assert shows_code(draw.get_image_obj(), LEFT)


def test_longest_address_does_not_grow_the_code():
    draw = Draw()
    draw.draw_login_code("Me", "http://192.168.100.100:8080/", False, False)
    assert shows_code(draw.get_image_obj(), LEFT)


def test_code_decodes(tmp_path):
    cv2 = pytest.importorskip("cv2")
    draw = Draw()
    draw.draw_login_code("Me", LAN_URL, True, True)
    draw.dark_mode_flip()
    draw.get_image_obj().save(tmp_path / "code.png")
    assert cv2.QRCodeDetector().detectAndDecode(cv2.imread(str(tmp_path / "code.png")))[0] == LAN_URL
