"""Setting the clock up from a phone, and changing its settings later, over real HTTP."""
import http.client
import json
import os
import shutil
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
import requests

import main
from lib import access, spotify_reauth, startup_address
from lib.clock import Clock
from lib.display_settings import DisplaySettings, display_settings
from lib.draw import Draw, login_code
from lib.first_start import FirstStart
from lib.phone_server import PhoneServer
from lib.phone_site import PhoneSite
from lib.settings_file import CHOICES, find_mistakes, is_set_up, read_keys, read_settings, write_keys, write_settings
from lib.setup_screen import draw_first_start, draw_progress, draw_settings_address, draw_settings_code
from tests.conftest import REPO, SCOPE

GOOD = {"spot_client_id_me": "goodid", "spot_client_secret_me": "goodsecret", "ow_key": "goodweather"}
FOR_TWO = {**GOOD, "spot_client_id_you": "goodid", "spot_client_secret_you": "goodsecret"}
HOST = "192.168.1.50"


@pytest.fixture(autouse=True)
def fresh_config(monkeypatch):
    """The real settings page writes to config/, so put that back afterwards."""
    monkeypatch.setattr(spotify_reauth, "PORT", 0)
    monkeypatch.setattr(spotify_reauth, "get_lan_ip", lambda: HOST)
    shutil.copytree("config", "config-before")
    yield
    shutil.rmtree("config")
    os.rename("config-before", "config")


@pytest.fixture
def no_keys():
    os.remove("config/keys.json")


@pytest.fixture
def internet(monkeypatch):
    """Spotify and OpenWeather, which only accept the keys in GOOD."""
    fake = SimpleNamespace(is_up=True, status=None, urls=[])

    def request(self, method, url, params=None, data=None, auth=None, **kwargs):
        fake.urls.append(url)
        if not fake.is_up:
            raise requests.exceptions.ConnectionError(f"{url} {params}")
        response = requests.Response()
        response.status_code, body = answer(url, params or {}, data or {}, auth)
        if fake.status:
            response.status_code = fake.status
        response._content = json.dumps(body).encode()
        return response

    def answer(url, params, data, auth):
        if "spotify" in url and data.get("grant_type") == "client_credentials":
            if auth[0] != "goodid":
                return 400, {"error": "invalid_client", "error_description": "Failed to get client"}
            if auth[1] != "goodsecret":
                return 400, {"error": "invalid_client", "error_description": "Invalid client"}
            return 200, {"access_token": "app"}
        if "spotify" in url:
            return 200, {"access_token": "new", "refresh_token": "new", "token_type": "Bearer", "expires_in": 3600, "scope": SCOPE}
        if params.get("appid") not in ("goodweather", "DUMMY_OW_KEY"):
            return 401, {}
        return (404, {}) if params.get("zip") == "00000" else (200, {"lat": 1, "lon": 2})
    monkeypatch.setattr(requests.Session, "request", request)
    return fake


class Phone:
    """A browser: it keeps cookies, follows redirects and sends an Origin."""
    def __init__(self, site):
        self.site, self.cookie, self.host = site, "", f"{HOST}:{site.port}"

    def ask(self, method, path, form=None, port=None, **headers):
        port = port or self.site.port
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {"Host": f"{HOST}:{port}", "Cookie": self.cookie, **headers}
        if form is not None:
            headers = {"Origin": f"http://{HOST}:{port}", "Content-Type": "application/x-www-form-urlencoded", **headers}
        connection.request(method, path, urlencode(form) if form is not None else None, headers)
        response = connection.getresponse()
        body = response.read().decode(errors="replace")
        connection.close()
        if response.getheader("Set-Cookie"):
            self.cookie = response.getheader("Set-Cookie").split(";")[0]
        return SimpleNamespace(status=response.status, body=body, headers=response.headers, location=response.getheader("Location"))

    def follow(self, response):
        while response.location and "spotify.com" not in response.location:
            url = urlparse(response.location)
            response = self.ask("GET", f"{url.path}?{url.query}", port=url.port)
        return response

    def get(self, path):
        return self.follow(self.ask("GET", path))

    def post(self, path, form=None):
        return self.follow(self.ask("POST", path, form or {}))

    def unlock(self):
        self.post("/code")
        return self.post("/unlock", {"code": self.site.access.code()})

    def log_in(self, whose="me"):
        """Goes through Spotify's page and back."""
        away = self.get(f"/login/start?user={whose}")
        state = parse_qs(urlparse(away.location).query)["state"][0]
        return self.follow(self.ask("GET", "/callback?" + urlencode({"code": "x", "state": state}), port=int(state.split("~")[0].split(":")[1])))


@pytest.fixture
def make_phone():
    servers = []

    def make(first_start=False):
        site = PhoneSite(first_start, MagicMock())
        server = PhoneServer(site)
        assert server.start()
        servers.append(server)
        return Phone(site)
    yield make
    for server in servers:
        server.site._stop_login_server()
        server.stop()


def saved_settings():
    return json.loads(Path("config/display_settings.json").read_text())


# ---- The code ----

def test_code_works_once(monkeypatch):
    door = access.Access(MagicMock())
    door.request()
    code = door.code()
    assert len(code) == 6 and code.isdigit()
    door.request()
    assert door.code() == code  # asking again doesn't change it
    session = door.unlock(code)
    assert door.is_open(session) and not door.is_open("") and not door.is_open("guess")
    assert door.code() is None and door.unlock(code) is None


def test_code_and_session_run_out(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(access.time, "monotonic", lambda: now[0])
    door = access.Access(MagicMock())
    door.request()
    session = door.unlock(door.code())
    door.request()
    code = door.code()
    now[0] += access.CODE_SECONDS
    assert door.code() is None and door.unlock(code) is None
    now[0] += access.SESSION_SECONDS
    assert not door.is_open(session)


def test_guessing_is_locked_out(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(access.time, "monotonic", lambda: now[0])
    door = access.Access(MagicMock())
    door.request()
    code = door.code()
    for _ in range(access.WRONG_TRIES):
        assert door.unlock("nope é") is None
    assert door.is_locked() and door.unlock(code) is None
    door.request()
    assert door.code() is None
    now[0] += access.LOCKOUT_SECONDS
    door.request()
    assert door.code()


def test_nothing_opens_without_the_code(make_phone):
    phone = make_phone()
    before = saved_settings(), read_keys()
    for path in ("/settings", "/keys", "/login", "/login/start?user=me", "/login/done", "/nothing"):
        assert phone.ask("GET", path).location == "/"
    for path in ("/settings", "/keys", "/later"):
        assert phone.ask("POST", path, {"name_1": "Eve", **GOOD}).location == "/"
    assert "Enter the code" in phone.get("/").body
    assert phone.site.access.code() is None  # just loading the page doesn't change the clock's screen
    assert phone.site.login_server is None
    assert before == (saved_settings(), read_keys())


def test_wrong_code_says_so(make_phone):
    phone = make_phone()
    assert "has run out" in phone.post("/unlock", {"code": "123456"}).body
    phone.post("/code")
    wrong = "000000" if phone.site.access.code() != "000000" else "111111"
    assert "isn&#x27;t the code on the clock" in phone.post("/unlock", {"code": wrong}).body
    for _ in range(4):
        response = phone.post("/unlock", {"code": wrong})
    assert response.status == 429 and "Wait a minute" in response.body


def test_code_can_be_typed_with_a_space(make_phone):
    phone = make_phone()
    phone.post("/code")
    code = phone.site.access.code()
    assert "<h1>Settings" in phone.post("/unlock", {"code": f"{code[:3]} {code[3:]}"}).body


# ---- The server ----

def test_other_websites_cannot_send_forms(make_phone):
    phone = make_phone()
    phone.unlock()
    for origin in ("http://evil.example", "null", "https://192.168.1.50"):
        assert phone.ask("POST", "/settings", {"name_1": "Eve"}, Origin=origin).status == 403
    assert phone.ask("POST", "/code", {}, Host="evil.example").status == 403
    assert phone.ask("GET", "/", Host="evil.example:8080").status == 400
    assert saved_settings()["clock_names"]["name_1"] == "Me"


def test_easy_name_leads_to_the_address(make_phone):
    phone = make_phone()
    assert phone.ask("GET", "/settings", Host="emma.local:8080").location == f"http://{HOST}:{phone.site.port}/settings"
    assert phone.ask("GET", "//evil.example", Host="emma.local:8080").location == f"http://{HOST}:{phone.site.port}/evil.example"


def test_big_and_broken_requests(make_phone):
    phone = make_phone()
    assert phone.ask("POST", "/unlock", {"code": "1" * 20000}).status == 413
    assert phone.ask("POST", "/unlock", {}, **{"Content-Length": "-1"}).status == 413
    assert phone.ask("GET", "/", Cookie='clock="; ;=,').status == 200


def test_a_crash_is_not_shown(make_phone, monkeypatch):
    phone = make_phone()
    phone.unlock()
    monkeypatch.setattr("lib.phone_site.read_settings", MagicMock(side_effect=OSError("/secret/path")))
    response = phone.get("/settings")
    assert response.status == 500 and "/secret/path" not in response.body


def test_pages_load_nothing_from_elsewhere(make_phone):
    phone = make_phone()
    page = phone.unlock()
    policy = page.headers["Content-Security-Policy"]
    nonce = policy.split("'nonce-")[1].split("'")[0]
    assert "default-src 'none'" in policy and f"nonce='{nonce}'" in page.body and "%NONCE%" not in page.body
    assert page.headers["Cache-Control"] == "no-store"
    assert "src=" not in page.body and "stylesheet" not in page.body
    font = phone.ask("GET", "/clock.woff")
    assert font.status == 200 and font.headers["Content-Type"] == "font/woff"


# ---- Settings ----

def test_changing_settings(make_phone, save_token, internet):
    save_token()
    phone = make_phone()
    phone.unlock()
    form = {**read_settings(), "name_1": "Zoë", "zip_code": "02139", "unit": "c", "hours": "24", "dark": "sunset", "side": "left", "night_start": "22", "night_end": "7"}
    response = phone.post("/settings", form)
    assert "<h1>Saved" in response.body and f"{HOST}:{phone.site.port}" in response.body
    assert read_settings() == form and phone.site.is_finished()

    ds = DisplaySettings()  # as the restarted clock will read it
    assert (ds.name_1, ds.zip_code, ds.metric_units, ds.twenty_four_hour_clock) == ("Zoë", "02139", True, True)
    assert (ds.sunset_flip, ds.always_dark_mode, ds.album_art_right_side) == (True, False, False)
    assert (ds.night_start_hour, ds.night_end_hour) == (22, 7)
    assert saved_settings()["main_settings"]["sleep_epd"] is True  # not on the page, so left alone


@pytest.mark.parametrize("change, message", [
    ({"name_1": ""}, "Type a name"), ({"name_1": "A" * 15}, "too long"), ({"zip_code": "9210"}, "5 digits"),
    ({"zip_code": "٠١٢٣٤"}, "5 digits"), ({"zip_code": "00000"}, "know the zip code"), ({"people": "two", "name_2": " "}, "Type a name"),
])
def test_mistakes_save_nothing(make_phone, internet, change, message):
    phone = make_phone()
    phone.unlock()
    before = saved_settings()
    response = phone.post("/settings", {**read_settings(), **change})
    assert response.status == 422 and message in response.body
    assert saved_settings() == before and not phone.site.is_finished()


def test_every_choice_is_checked_and_survives_a_round_trip():
    form = {**read_settings(), "name_1": "A", "name_2": "B"}
    for field, choices in CHOICES.items():
        assert field in find_mistakes({**form, field: "nonsense"})
        for choice in choices:
            changed = {**form, field: choice}
            assert find_mistakes(changed) == {}
            write_settings(changed)
            assert read_settings() == changed


def test_names_are_escaped(make_phone, save_token):
    save_token()
    write_settings({**read_settings(), "name_1": "<b>'\"&"})
    phone = make_phone()
    assert "<b>'\"&" not in phone.unlock().body
    assert "&lt;b&gt;&#x27;&quot;&amp;" in phone.get("/settings").body


def test_offline_zip_change_is_still_saved(make_phone, internet, save_token):
    save_token()
    internet.is_up = False
    phone = make_phone()
    phone.unlock()
    phone.post("/settings", {**read_settings(), "zip_code": "10001"})
    assert read_settings()["zip_code"] == "10001"


# ---- Keys ----

def test_saved_keys_are_never_shown(make_phone):
    write_keys(FOR_TWO)
    phone = make_phone()
    phone.unlock()
    for path in ("/settings", "/keys"):
        body = phone.get(path).body
        assert not any(key in body for key in FOR_TWO.values())
    assert "Saved. Leave blank to keep it." in body


def test_replacing_one_key(make_phone, internet, save_token):
    save_token()
    write_keys({**FOR_TWO, "ow_alt_weather_zip": "kept"})
    phone = make_phone()
    phone.unlock()
    assert "OpenWeather didn&#x27;t accept" in phone.post("/keys", {"ow_key": "typo"}).body
    assert read_keys()["ow_key"] == "goodweather"
    phone.post("/keys", {"ow_key": " DUMMY_OW_KEY "})
    assert read_keys() == {**FOR_TWO, "ow_key": "DUMMY_OW_KEY"}
    assert not any("spotify" in url for url in internet.urls)  # those didn't change
    keys = Path("config/keys.json")
    assert json.loads(keys.read_text())["ow_alt_weather_zip"] == "kept"
    assert stat.S_IMODE(keys.stat().st_mode) == 0o600
    assert Path("cache/.authcache1").exists()


@pytest.mark.parametrize("keys, message", [
    ({"spot_client_id_me": "typo"}, "know this Client ID"), ({"spot_client_secret_me": "typo"}, "accept this secret"),
    ({"ow_key": "typo"}, "accept this key"), ({"ow_key": "a b"}, "characters"), ({"spot_client_secret_me": "é"}, "characters"),
    ({"spot_client_id_me": ""}, "This one is needed"),
])
def test_wrong_keys_are_explained(make_phone, no_keys, internet, keys, message):
    phone = make_phone(first_start=True)
    phone.unlock()
    phone.post("/settings", {**read_settings(), "people": "one", "zip_code": ""})
    response = phone.post("/keys", {**GOOD, **keys})
    assert response.status == 422 and message in response.body
    assert response.body.count("role='alert'") == 1
    assert "goodweather" in response.body or "ow_key" in keys  # the rest needn't be typed again
    assert not Path("config/keys.json").exists()


@pytest.mark.parametrize("trouble", [{"is_up": False}, {"status": 503}])
def test_unreachable_services_are_not_called_wrong_keys(make_phone, no_keys, internet, trouble, caplog):
    vars(internet).update(trouble)
    phone = make_phone(first_start=True)
    phone.unlock()
    phone.post("/settings", {**read_settings(), "people": "one"})
    body = phone.post("/keys", GOOD).body
    assert body.count("Try again in a minute") == 2 and "accept" not in body
    assert not is_set_up() and "goodweather" not in caplog.text


def test_new_spotify_app_needs_a_new_login(make_phone, internet, save_token):
    save_token(authorized_at=time.time())
    phone = make_phone()
    phone.unlock()
    response = phone.post("/keys", {"spot_client_id_me": "goodid", "spot_client_secret_me": "goodsecret"})
    assert "Log in to Spotify" in response.body
    assert not Path("cache/.authcache1").exists() and not Path("cache/.authcache1.meta.json").exists()
    assert not phone.site.is_finished()


# ---- A first start, from end to end ----

def test_first_start_for_one(make_phone, no_keys, internet):
    assert not is_set_up()
    phone = make_phone(first_start=True)
    page = phone.unlock()
    assert "Step 1 of 3" in page.body and "92104" not in page.body
    assert "Step 2 of 3" in phone.post("/settings", {**read_settings(), "name_1": "Alex", "people": "one", "zip_code": "10001"}).body
    assert phone.site.steps_done() == 1 and saved_settings()["clock_names"]["name_1"] == "Me"  # not saved yet
    assert "Step 3 of 3" in phone.post("/keys", GOOD).body
    assert phone.site.steps_done() == 2 and is_set_up() and not phone.site.is_finished()
    assert "Your clock is ready" in phone.log_in().body
    assert phone.site.is_finished() and Path("cache/.authcache1").exists()
    assert phone.site.login_server is None
    assert read_settings()["name_1"] == "Alex"


def test_first_start_offers_every_choice(make_phone, no_keys, internet):
    phone = make_phone(first_start=True)
    page = phone.unlock()
    form = read_settings()
    assert all(f"name='{field}'" in page.body for field in form)
    chosen = {**form, "people": "one", "zip_code": "10001", "dark": "never", "side": "left", "hours": "24", "night_start": "23", "night_end": "8"}
    phone.post("/settings", chosen)
    phone.post("/keys", GOOD)
    assert read_settings() == chosen


def test_first_start_for_two(make_phone, no_keys, internet):
    phone = make_phone(first_start=True)
    phone.unlock()
    body = phone.post("/settings", {**read_settings(), "people": "two", "name_1": "Alex", "name_2": "Emma"}).body
    assert "Spotify for Alex" in body and "Spotify for Emma" in body
    assert "This one is needed" in phone.post("/keys", GOOD).body
    assert "Log in as Alex" in phone.post("/keys", FOR_TWO).body
    assert "Log in as Emma" in phone.log_in().body
    assert not phone.site.is_finished()
    assert "Your clock is ready" in phone.log_in("you").body
    assert Path("cache/.authcache2").exists() and phone.site.is_finished()


def test_unknown_zip_code_on_a_first_start(make_phone, no_keys, internet):
    phone = make_phone(first_start=True)
    phone.unlock()
    phone.post("/settings", {**read_settings(), "people": "one", "zip_code": "00000"})
    body = phone.post("/keys", GOOD).body
    assert "zip code 00000" in body and "Change it" in body
    assert "goodid" in phone.post("/settings", {**read_settings(), "people": "one", "zip_code": "10001"}).body
    assert "Step 3" in phone.post("/keys", GOOD).body


def test_login_can_wait(make_phone, no_keys, internet, monkeypatch):
    phone = make_phone(first_start=True)
    phone.unlock()
    assert phone.post("/later").status == 404  # nothing is saved yet
    phone.post("/settings", {**read_settings(), "people": "one"})
    phone.post("/keys", GOOD)
    assert "Your clock is ready" in phone.post("/later").body and phone.site.is_finished()


def test_clock_moves_on_if_the_phone_leaves(make_phone, no_keys, internet, monkeypatch):
    phone = make_phone(first_start=True)
    phone.unlock()
    phone.post("/settings", {**read_settings(), "people": "one"})
    phone.post("/keys", GOOD)
    now = time.monotonic()
    monkeypatch.setattr("lib.phone_site.time.monotonic", lambda: now + 601)
    assert phone.site.is_finished() and not phone.site.is_phone_here()


def test_adding_a_second_person_later(make_phone, internet, save_token):
    save_token()
    write_keys({**GOOD, "spot_client_id_you": "", "spot_client_secret_you": ""})
    phone = make_phone()
    phone.unlock()
    body = phone.post("/settings", {**read_settings(), "people": "two", "name_2": "Emma"}).body
    assert "Spotify for Emma" in body and read_settings()["people"] == "one"
    assert "Log in as Emma" in phone.post("/keys", {"spot_client_id_you": "goodid", "spot_client_secret_you": "goodsecret"}).body
    assert read_settings()["people"] == "two"


def test_logging_in_again_needs_no_restart(make_phone, internet, save_token):
    save_token(authorized_at=time.time() - 16.5 * 86400)
    phone = make_phone()
    assert "163 days left" in phone.unlock().body
    assert "You're logged in" in phone.log_in().body
    assert not phone.site.is_finished()
    phone.site.on_change.assert_called()


def test_screen_never_sees_a_used_code_without_its_phone(make_phone):
    """Or a first start would show another QR code instead of the progress."""
    phone, seen = make_phone(first_start=True), []
    phone.site.on_change = phone.site.access.on_change = lambda: seen.append((phone.site.access.code(), phone.site.is_phone_here()))
    phone.unlock()
    assert len(seen) == 2 and seen[1] == (None, True)


# ---- The clock ----

def test_first_start_screens(no_keys, internet, monkeypatch):
    drawn = []
    first = FirstStart()
    monkeypatch.setattr(first.display, "epd", None)
    for name in ("draw_first_start", "draw_progress"):
        monkeypatch.setattr(f"lib.first_start.{name}", lambda *args, name=name: drawn.append((name, args[2:])))
    thread = threading.Thread(target=first.run, daemon=True)
    thread.start()

    def wait_for(name, *args):
        deadline = time.monotonic() + 5
        while not (drawn and drawn[-1][0] == name and drawn[-1][1][-len(args):] == args):
            assert time.monotonic() < deadline, drawn
            time.sleep(0.01)
    while not first.site.access.code():
        time.sleep(0.01)
    try:
        wait_for("draw_first_start", f"http://{HOST}:{first.site.port}/", first.site.access.code())
        phone = Phone(first.site)
        phone.post("/unlock", {"code": first.site.access.code()})
        wait_for("draw_progress", 0)
        phone.post("/settings", {**read_settings(), "people": "one"})
        wait_for("draw_progress", 1)
        Phone(first.site).post("/code")  # opened in another browser
        wait_for("draw_first_start", first.site.access.code())
        phone.post("/unlock", {"code": first.site.access.code()})
        phone.post("/keys", GOOD)
        wait_for("draw_progress", 2)
        phone.log_in()
        thread.join(5)
        assert not thread.is_alive()
    finally:
        first.server.stop()


def test_first_start_survives_a_broken_display(no_keys, monkeypatch):
    first = FirstStart()
    monkeypatch.setattr(first.display, "show", MagicMock(side_effect=OSError("SPI")))
    waits = []

    def wait(seconds):
        waits.append(seconds)
        first.site._is_finished = len(waits) == 2
    monkeypatch.setattr(first.changed, "wait", wait)
    first.run()
    first.server.stop()
    assert waits == [30, 30]


@pytest.mark.parametrize("single, art_right, box", [(True, True, "right"), (True, False, "left"), (False, False, "right")])
@pytest.mark.parametrize("dark", [True, False])
def test_code_covers_half_the_screen(monkeypatch, single, art_right, box, dark):
    for name, value in {"single_user": single, "album_art_right_side": art_right, "always_dark_mode": dark, "sunset_flip": False}.items():
        monkeypatch.setattr(display_settings, name, value)
    clock = Clock()
    clock.weather_info, clock.sunset_info = (1, 2, 3), (20, 0)
    for user in clock.users:
        user.login.needs_reauth = False
        user.get_spotipy_info = lambda: ("Song", "Artist", "is listening to", "album", "Album", None, "Album")
    clock.build_image("1:00pm")
    before = clock.image_obj.get_image_obj().convert("L")
    clock.phone_site.access.request()
    clock.image_obj.clear_image()
    clock.build_image("1:00pm")
    after = clock.image_obj.get_image_obj().convert("L")
    left, right = (0, 0, 199, 224), (202, 0, 400, 224)
    covered, other = (right, left) if box == "right" else (left, right)
    assert before.crop(other).tobytes() == after.crop(other).tobytes()
    assert before.crop((0, 224, 400, 300)).tobytes() == after.crop((0, 224, 400, 300)).tobytes()
    assert before.crop(covered).tobytes() != after.crop(covered).tobytes()


def test_code_shows_at_night_too(monkeypatch):
    clock = Clock()
    monkeypatch.setattr("lib.clock.dt", SimpleNamespace(now=lambda: SimpleNamespace(hour=23)))
    clock.logins.logged_out = []
    assert clock.is_night()
    clock.phone_site.access.request()
    assert clock.wake.is_set() and not clock.is_night()


def test_night_hours_can_be_changed(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(display_settings, "night_start_hour", 23)
    monkeypatch.setattr(display_settings, "night_end_hour", 8)
    nights = []
    for hour in range(24):
        monkeypatch.setattr("lib.clock.dt", SimpleNamespace(now=lambda: SimpleNamespace(hour=hour)))
        nights += [hour] if clock.is_night() else []
    assert nights == [0, 1, 2, 3, 4, 5, 6, 7, 23]


def test_clock_restarts_for_new_settings(monkeypatch):
    class Restarted(BaseException):
        pass
    clock = Clock()
    monkeypatch.setattr("lib.clock.restart", MagicMock(side_effect=Restarted))
    monkeypatch.setattr(clock, "day", lambda: clock.phone_site.finish())
    monkeypatch.setattr(clock, "is_night", lambda: False)
    clock.phone_site.saved_at = time.monotonic()
    with pytest.raises(Restarted):
        clock.tick_tock()


def test_restart_runs_the_same_command(monkeypatch):
    from lib import restart
    execv = MagicMock()
    monkeypatch.setattr(restart.os, "execv", execv)
    monkeypatch.setattr(restart, "sleep", lambda seconds: None)
    monkeypatch.setattr(restart.sys, "orig_argv", ["python3", "main.py", "-v", "--clock"])
    monkeypatch.setattr(restart.logging, "shutdown", lambda: None)
    restart.restart()
    assert execv.call_args.args[1][1:] == ["main.py", "-v", "--clock"]


def test_settings_page_can_be_turned_off(monkeypatch):
    server = MagicMock()
    monkeypatch.setattr("lib.clock.PhoneServer", server)
    clock = Clock()
    monkeypatch.setattr(display_settings, "settings_page", False)
    clock.start_settings_page()
    server.assert_not_called()
    monkeypatch.setattr(display_settings, "settings_page", True)
    clock.start_settings_page()
    server.return_value.start.assert_called_once()


@pytest.mark.parametrize("arguments, has_keys, runs_setup", [
    (["--clock"], False, True), (["--clock"], True, False), (["--local"], False, False), ([], False, False)])
def test_when_setup_runs(monkeypatch, arguments, has_keys, runs_setup):
    if not has_keys:
        os.remove("config/keys.json")
    first_start, clock, restart = MagicMock(), MagicMock(), MagicMock()
    for name, fake in (("FirstStart", first_start), ("Clock", clock), ("restart", restart)):
        monkeypatch.setattr(main, name, fake)
    monkeypatch.setattr("sys.argv", ["main.py", *arguments])
    monkeypatch.setattr("sys.excepthook", None)
    main.main()
    assert first_start.return_value.run.called == restart.called == runs_setup


# ---- The address after plugging in ----

@pytest.fixture
def uptime(monkeypatch, tmp_path):
    file = tmp_path / "uptime"
    monkeypatch.setattr(startup_address, "UPTIME_FILE", file)

    def set_uptime(seconds):
        file.write_text(f"{seconds} 12.34\n")
    set_uptime(60.5)
    return set_uptime


@pytest.fixture
def plugged_in(monkeypatch, uptime):
    """Makes a clock that has just started, with its settings page on and everyone logged in."""
    monkeypatch.setattr("lib.phone_site.socket.gethostname", lambda: "emma")

    def make():
        clock = Clock()
        clock.display = MagicMock()
        clock.weather_info, clock.sunset_info = (1, 2, 3), (20, 0)
        clock.weather_updated_at = time.time()
        for user in clock.users:
            user.login.needs_reauth = False
            user.get_spotipy_info = lambda: ("Song", "Artist", "is listening to", "album", "Album", None, "Album")
        clock.phone_site.port = 8080
        monkeypatch.setattr(clock, "_wait_for_next_refresh", lambda time_str: None)
        return clock
    return make


def test_address_shows_for_two_minutes(plugged_in, monkeypatch):
    clock = plugged_in()
    monkeypatch.setattr(clock, "is_night", lambda: False)  # whenever the tests run
    assert clock.address.seconds_left() == float("inf")
    clock.day()
    assert clock.address.find() == [f"{HOST}:8080", "emma.local:8080"]
    assert 115 < clock.address.seconds_left() <= 120
    clock.day()  # a new song doesn't start the countdown over
    clock.address._ends = time.monotonic() + 0.05
    assert clock.wait(5) is True
    assert clock.address.find() == []
    assert clock.wait(0.02) is False  # only the first wait ends early
    clock.day()
    assert clock.address.seconds_left() == float("inf")


def test_time_correction_while_drawing_does_not_put_the_clock_ahead(plugged_in, monkeypatch):
    clock = plugged_in()
    real_time, correction = time.time, [0]
    monkeypatch.setattr("lib.clock.time", lambda: real_time() + correction[0])
    clock.display.show.side_effect = lambda image: correction.__setitem__(0, 270)
    clock.day()
    assert 0 <= clock.time_elapsed < 60


def test_address_does_not_show_after_a_mere_restart(plugged_in, uptime):
    uptime(3600)
    assert plugged_in().address.find() == []


def test_address_gives_up_if_wifi_comes_too_late(plugged_in, uptime, monkeypatch):
    monkeypatch.setattr(spotify_reauth, "get_lan_ip", lambda: None)
    clock = plugged_in()
    clock.day()
    assert clock.address.find() == [] and clock.address.seconds_left() == float("inf")
    monkeypatch.setattr(spotify_reauth, "get_lan_ip", lambda: HOST)
    assert clock.address.find()
    uptime(3600)
    assert clock.address.find() == []


def test_address_makes_way(plugged_in, monkeypatch):
    clock = plugged_in()
    clock.phone_site.access.request()
    assert clock.build_image("1:00pm") == []  # the code is more urgent
    clock = plugged_in()
    clock.users[0].login.needs_reauth = True
    monkeypatch.setattr("lib.logins.LoginServer", MagicMock())
    assert clock.build_image("1:00pm") == []
    clock = plugged_in()
    clock.phone_site._last_seen = time.monotonic()
    assert clock.address.find() == []
    clock = plugged_in()
    clock.phone_site.port = 0  # the settings page is off
    assert clock.address.find() == []


def test_address_shows_before_the_moon(plugged_in, monkeypatch):
    clock = plugged_in()
    monkeypatch.setattr("lib.clock.dt", SimpleNamespace(now=lambda: SimpleNamespace(hour=23)))
    assert not clock.is_night()
    clock.address._ends = 0.0
    assert clock.is_night()


@pytest.mark.parametrize("dark", [True, False])
@pytest.mark.parametrize("on_right", [True, False])
@pytest.mark.parametrize("address", ["192.168.1.50:8080", "192.168.100.100:8089"])
def test_address_code_decodes(tmp_path, dark, on_right, address):
    cv2 = pytest.importorskip("cv2")
    image = Draw()
    draw_settings_address(image, [address, "a-very-long-name-for-a-clock-on-the-shelf.local:8080"], on_right, dark)
    if dark:
        image.dark_mode_flip()
    image.get_image_obj().save(tmp_path / "code.png")
    assert cv2.QRCodeDetector().detectAndDecode(cv2.imread(str(tmp_path / "code.png")))[0] == f"http://{address}/"


def test_address_panel_text_is_clear_of_the_code():
    """In dark mode the code's white margin would cut into it."""
    light, dark = Draw(), Draw()
    for image, is_dark in ((light, False), (dark, True)):
        draw_settings_address(image, ["192.168.1.50:8080", "emma.local:8080"], True, is_dark)
    words = (204, 193, 400, 223)
    assert light.get_image_obj().crop(words).tobytes() == dark.get_image_obj().crop(words).tobytes()


# ---- Drawings ----

def test_setup_code_decodes(tmp_path):
    cv2 = pytest.importorskip("cv2")
    for url in ("http://192.168.1.50:8080/", "http://192.168.100.100:8080/", "http://10.0.0.2:8089/"):
        image = Draw()
        draw_first_start(image, "2:02pm", url, "482913")
        image.get_image_obj().save(tmp_path / "code.png")
        assert cv2.QRCodeDetector().detectAndDecode(cv2.imread(str(tmp_path / "code.png")))[0] == f"{url}#482913"
        assert login_code(f"{url}#482913").width <= 165


@pytest.mark.parametrize("mode", ["L", "1"])
def test_setup_screens_draw_in_every_mode(mode):
    for draw in (lambda image: draw_first_start(image, "12:59pm", None, "000000"),
                 lambda image: draw_first_start(image, "12:59pm", "http://192.168.100.100:8089/", "000000"),
                 lambda image: draw_progress(image, "23:59", 2), lambda image: draw_settings_code(image, "000000", False),
                 lambda image: draw_settings_address(image, ["192.168.100.100:8089", "a.local:8089"], True, False)):
        image = Draw()
        image.image_mode = mode
        image.clear_image()
        draw(image)
        assert image.get_image_obj().convert("L").getextrema() == (0, 255)


def test_font_is_there():
    assert (REPO / "docs/fonts/clock.woff").is_file()
