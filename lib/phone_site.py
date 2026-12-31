"""
Setting the clock up from a phone, and changing it later: what each page does.
The web server around it is in lib/phone_server.py.

Changes are kept in memory until they're complete, then saved together. The
clock then restarts to use them.
"""
import socket
import time
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from lib import phone_pages as pages
from lib import spotify_reauth
from lib.access import Access
from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.key_check import check_keys
from lib.settings_file import (
    SPOTIFY_FIELDS, WEATHER_FIELD, Form, find_mistakes, needed_keys, read_keys, read_settings, write_keys, write_settings)
from lib.spotify_login import SpotifyLogin

PHONE_AWAY_SECONDS = 10 * 60


class Reply(NamedTuple):
    status: int = 200
    page: str = ""
    location: str = ""  # where to send the phone instead
    session: str = ""  # a new session to remember
    is_last: bool = False  # the clock may restart once this has been sent


def go_to(location: str, **kwargs) -> Reply:
    return Reply(303, location=location, **kwargs)


class PhoneSite:
    def __init__(self, is_first_start: bool, on_change: Callable[[], None]):
        """on_change is called, maybe from another thread, when the clock's screen may need redrawing."""
        self.is_first_start = is_first_start
        self.on_change = on_change
        self.access = Access(on_change)
        self.port = 0  # set by the server
        self.new_settings: Form = {}
        self.new_keys: Form = {}
        self.saved_at: Optional[float] = None
        self.login_server: Optional[spotify_reauth.LoginServer] = None
        self._is_finished = False
        self._last_seen = float("-inf")

    # ---- What the clock wants to know -------------------------------------------------------------
    def is_phone_here(self) -> bool:
        return time.monotonic() - self._last_seen < PHONE_AWAY_SECONDS

    def is_finished(self) -> bool:
        """Whether there are saved changes to restart for, and nobody is still logging in."""
        return self._is_finished or self.saved_at is not None and time.monotonic() - self.saved_at > PHONE_AWAY_SECONDS

    def steps_done(self) -> int:
        """How much of a first start is done: the settings, then the keys. The last step is logging in."""
        return 2 if self.saved_at is not None else 1 if self.new_settings else 0

    def finish(self) -> None:
        if self.saved_at is not None:
            self._is_finished = True
            self.on_change()

    # ---- Pages ------------------------------------------------------------------------------------
    def get(self, path: str, query: Dict[str, str], session: str) -> Reply:
        if not self.access.is_open(session):
            return Reply(page=pages.code_page()) if path == "/" else go_to("/")
        self._last_seen = time.monotonic()
        if path == "/":
            return go_to(self._next_step())
        if path == "/settings":
            return Reply(page=self._settings_page(self._settings(), {}))
        if path == "/keys":
            return Reply(page=self._keys_page({}))
        if path == "/login":
            return self._login()
        if path == "/login/start":
            return self._start_login(query.get("user", ""))
        if path == "/login/done":
            return self._finish_login()
        return Reply(404, pages.message_page("There's nothing here."))

    def post(self, path: str, form: Dict[str, str], session: str) -> Reply:
        if path == "/code":
            self.access.request()
            return go_to("/")
        if path == "/unlock":
            return self._unlock(form.get("code", ""))
        if not self.access.is_open(session):
            return go_to("/")
        self._last_seen = time.monotonic()
        if path == "/settings":
            return self._submit_settings(form)
        if path == "/keys":
            return self._submit_keys(form)
        if path == "/later" and self.saved_at is not None:
            return self._done()
        return Reply(404, pages.message_page("There's nothing here."))

    def _unlock(self, attempt: str) -> Reply:
        session = self.access.unlock("".join(attempt.split()))
        if session:
            self._last_seen = time.monotonic()
            self.on_change()
            return go_to("/", session=session)
        if self.access.is_locked():
            return Reply(429, pages.code_page("Too many tries. Wait a minute, then ask for a new code."))
        if not self.access.code():
            return Reply(403, pages.code_page("That code has run out. Ask for a new one."))
        return Reply(403, pages.code_page("That isn't the code on the clock."))

    def _next_step(self) -> str:
        if not self.is_first_start:
            return "/login" if self.saved_at is not None else "/settings"
        return ("/settings", "/keys", "/login")[self.steps_done()]

    def _step(self, number: int) -> str:
        return f"Step {number} of 3" if self.is_first_start else ""

    # ---- Settings ---------------------------------------------------------------------------------
    def _settings(self) -> Form:
        settings = {**read_settings(), **self.new_settings}
        if self.is_first_start and not self.new_settings:
            settings["zip_code"] = ""  # the one in the file is only an example
        return settings

    def _settings_page(self, form: Form, mistakes: Dict[str, str]) -> str:
        if self.is_first_start:
            return pages.first_settings_page(form, mistakes)
        return pages.settings_page(form, mistakes, self._login_statuses())

    def _submit_settings(self, submitted: Dict[str, str]) -> Reply:
        old = self._settings()
        form = {field: submitted.get(field, value).strip() for field, value in old.items()}
        mistakes = find_mistakes(form)
        if not mistakes and self._is_zip_code_wrong(form["zip_code"]):
            mistakes = {"zip_code": f"OpenWeather doesn't know the zip code {form['zip_code']}."}
        if mistakes:
            return Reply(422, self._settings_page(form, mistakes))
        self.new_settings = form
        self.on_change()
        if self.is_first_start or not self._has_all_keys():
            return go_to("/keys")
        return self._save()

    def _is_zip_code_wrong(self, zip_code: str) -> bool:
        """Asks OpenWeather about a new zip code, if there's already a key to ask with."""
        keys = read_keys()
        if not zip_code or zip_code == read_settings()["zip_code"] or not keys[WEATHER_FIELD]:
            return False
        return "zip_code" in check_keys(keys, [], True, zip_code)

    # ---- Keys -------------------------------------------------------------------------------------
    def _people(self) -> List[Tuple[str, str]]:
        settings = self._settings()
        people = [("me", settings["name_1"]), ("you", settings["name_2"])]
        return people[:1] if settings["people"] == "one" else people

    def _has_all_keys(self) -> bool:
        keys = {**read_keys(), **self.new_keys}
        return all(keys[field] for field in needed_keys(self._settings()["people"]))

    def _keys_page(self, mistakes: Dict[str, str]) -> str:
        return pages.keys_page(
            self._people(), self.new_keys, read_keys(), mistakes, display_settings.reauth_page, self._step(2))

    def _submit_keys(self, submitted: Dict[str, str]) -> Reply:
        needed = needed_keys(self._settings()["people"])
        self.new_keys = {field: submitted[field].strip() for field in needed if submitted.get(field, "").strip()}
        saved = read_keys()
        keys = {**saved, **self.new_keys}
        mistakes = {field: "This one is needed." for field in needed if not keys[field]}
        if not mistakes:
            changed = {field for field in needed if keys[field] != saved[field]}
            mistakes = check_keys(
                keys, [whose for whose, _ in self._people() if changed & set(SPOTIFY_FIELDS[whose])],
                WEATHER_FIELD in changed, self._settings()["zip_code"])
        if mistakes:
            return Reply(422, self._keys_page(mistakes))
        return self._save()

    # ---- Saving -----------------------------------------------------------------------------------
    def _save(self) -> Reply:
        old_keys = read_keys()
        if self.new_keys:
            write_keys(self.new_keys)
        for whose, (id_field, _) in SPOTIFY_FIELDS.items():
            if self.new_keys.get(id_field, old_keys[id_field]) != old_keys[id_field]:
                self._login_of(whose).forget()  # it only works with the app it was made for
        write_settings(self._settings())
        self.new_keys = {}
        self.saved_at = time.monotonic()
        logger.info("Saved new settings from a phone")
        self.on_change()
        return go_to("/login") if self._next_to_log_in() else self._done()

    def _done(self) -> Reply:
        self._stop_login_server()
        return Reply(page=pages.done_page(self.addresses(), self.is_first_start), is_last=True)

    def addresses(self) -> List[str]:
        ip, name = spotify_reauth.get_lan_ip(), socket.gethostname().split(".")[0]
        return [f"{host}:{self.port}" for host in (ip, f"{name}.local") if host]

    # ---- Logging in to Spotify --------------------------------------------------------------------
    def _login_of(self, whose: str) -> SpotifyLogin:
        return SpotifyLogin(dict(self._people()).get(whose, whose), main_user=whose == "me")

    def _login_statuses(self) -> List[Tuple[str, str, str]]:
        statuses = []
        for whose, name in self._people():
            login = self._login_of(whose)
            days = login.days_left()
            if not login.is_saved():
                status = "Not logged in"
            elif days is None:
                status = "Logged in"
            else:
                status = f"{days} days left" if days else "Expired"
            statuses.append((whose, name, status))
        return statuses

    def _next_to_log_in(self) -> Optional[Tuple[str, str]]:
        return next(((whose, name) for whose, name in self._people() if not self._login_of(whose).is_saved()), None)

    def _login(self) -> Reply:
        person = self._next_to_log_in()
        if person and self.saved_at is not None:
            return Reply(page=pages.login_page(*person, self._step(3)))
        return self._done() if self.saved_at is not None else go_to("/")

    def _start_login(self, whose: str) -> Reply:
        """Sends the phone to a login server, which sends it back to /login/done."""
        if whose not in dict(self._people()) or not all(read_keys()[field] for field in SPOTIFY_FIELDS[whose]):
            return go_to("/")
        ip = spotify_reauth.get_lan_ip()
        if not ip:
            return Reply(503, pages.message_page("The clock isn't on Wi-Fi. Try again in a minute."))
        self._stop_login_server()
        try:
            self.login_server = spotify_reauth.LoginServer(
                dict(self._people())[whose], whose == "me", on_success=self.on_change, return_to=f":{self.port}/login/done")
        except OSError as e:
            logger.error("Could not start the login server: %s", e)
            return Reply(503, pages.message_page("The clock is busy with another login. Try again in a minute."))
        return Reply(302, location=f"http://{ip}:{self.login_server.port}/")

    def _finish_login(self) -> Reply:
        self._stop_login_server()
        return self._login() if self.saved_at is not None else Reply(page=pages.logged_in_page())

    def _stop_login_server(self) -> None:
        if self.login_server:
            self.login_server.stop()
            self.login_server = None
