"""A Spotify login: its saved token, and the client that uses it."""
import json
import os
import random
import sys
import time
from typing import Any, Dict, Optional

import requests
import spotipy
from requests.exceptions import ReadTimeout
from spotipy.oauth2 import SpotifyOauthError

from lib.clock_logging import logger
from lib.display_settings import display_settings

# Spotify caps refresh tokens at 180 days from the moment of original
# authorization; refreshing the access token does not reset this clock.
# See: https://developer.spotify.com/blog/2026-06-18-refresh-token-expiration
REFRESH_TOKEN_LIFETIME_DAYS = 180

SCOPE = "user-read-private user-read-recently-played user-read-playback-state user-read-currently-playing"
REDIRECT_URI = "http://127.0.0.1:8080/callback"

# An access token is replaced this long before it expires
FRESHNESS_MARGIN_SECONDS = 120

NETWORK_ERRORS = (ReadTimeout, requests.exceptions.ConnectionError)


def backoff(retries: int) -> float:
    """Seconds to wait before trying again: longer each time, and never quite the same."""
    return min(16.0, 2.0 ** retries) + random.uniform(0, 1)


class SpotifyLogin:
    """
    One user's login. Making one only reads files: connect() is what reaches
    Spotify, and what sets sp, the client for everything else.
    """
    def __init__(self, name: str, main_user: bool):
        self.name = name
        self.cache_path = 'cache/.authcache1' if main_user else 'cache/.authcache2'
        self.meta_path = self.cache_path + '.meta.json'
        self.oauth: Optional[spotipy.oauth2.SpotifyOAuth] = None
        self.sp: Optional[spotipy.Spotify] = None
        self.token: Optional[str] = None
        self.token_expires_at: Optional[float] = None
        self.obtained_at: Optional[float] = self._load_obtained_at()
        self.needs_reauth: bool = False
        self.network_ok: bool = True
        self._load_credentials(whose='me' if main_user else 'you')

    def _load_credentials(self, whose: str) -> None:
        with open('config/keys.json', 'r', encoding='utf-8') as f:
            credentials = json.load(f)
        self.client_id = credentials[f'spot_client_id_{whose}']
        self.client_secret = credentials[f'spot_client_secret_{whose}']

    def _new_oauth_manager(self) -> spotipy.oauth2.SpotifyOAuth:
        return spotipy.oauth2.SpotifyOAuth(
            client_id=self.client_id,
            client_secret=self.client_secret,
            redirect_uri=REDIRECT_URI,
            scope=SCOPE,
            cache_handler=spotipy.CacheFileHandler(cache_path=self.cache_path),
            requests_timeout=10,
            open_browser=False,
        )

    def reauth_manager(self) -> spotipy.oauth2.SpotifyOAuth:
        """
        OAuth manager for logging in from a phone. Always shows Spotify's
        consent page, so whoever scans can see and switch the account.
        """
        manager = self._new_oauth_manager()
        manager.redirect_uri = display_settings.reauth_page
        manager.show_dialog = True
        return manager

    def _load_obtained_at(self) -> Optional[float]:
        try:
            with open(self.meta_path, 'r', encoding='utf-8') as f:
                return json.load(f).get('refresh_token_obtained_at')
        except (json.JSONDecodeError, OSError):
            return None

    def is_saved(self) -> bool:
        return os.path.exists(self.cache_path)

    def forget(self) -> None:
        for path in (self.cache_path, self.meta_path):
            if os.path.exists(path):
                os.remove(path)

    def _stamp_obtained(self) -> None:
        """
        Records that a brand-new refresh token was just issued. Only call this
        after a real authorization-code exchange — ordinary access-token
        refreshes don't reset Spotify's 180-day refresh-token clock, so
        stamping there would understate how soon re-auth is actually needed.
        """
        self.obtained_at = time.time()
        tmp_path = self.meta_path + '.tmp'
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump({'refresh_token_obtained_at': self.obtained_at}, f)
            os.replace(tmp_path, self.meta_path)
        except OSError as e:
            logger.error("Failed to record token issue date for %s: %s", self.name, e)

    def pick_up_new_login(self) -> None:
        """
        Notices when a login (lib/spotify_reauth.py, on another thread or in
        another process) has stored a new grant, and switches over to it.
        """
        obtained_at = self._load_obtained_at()
        if obtained_at is None or obtained_at == self.obtained_at:
            return
        logger.info("New Spotify authorization found for %s", self.name)
        self.obtained_at = obtained_at
        self.needs_reauth = False
        self.connect()

    def days_left(self) -> Optional[int]:
        """
        Days left on the refresh token's 180-day lifetime, or None if the
        original grant date isn't known yet (true until the next full
        re-authorization stamps it — see _stamp_obtained).
        """
        if self.obtained_at is None:
            return None
        remaining = self.obtained_at + REFRESH_TOKEN_LIFETIME_DAYS * 86400 - time.time()
        return max(0, int(remaining // 86400))

    def finish(self, code: str) -> bool:
        """
        Exchanges a fresh authorization code for tokens. Used by LoginServer
        (lib/spotify_reauth.py) once the user finishes the Spotify
        login/consent screen. Bypasses the cache lookup since the
        currently cached refresh token is the expired one being replaced.
        """
        self.oauth = self.reauth_manager()
        try:
            token_info = self.oauth.get_access_token(code, as_dict=True, check_cache=False)
        except (SpotifyOauthError, requests.exceptions.RequestException) as e:
            logger.error("Re-authorization failed for %s: %s", self.name, e)
            return False
        if not token_info:
            return False
        self._stamp_obtained()
        self._use_token(token_info)
        logger.info("%s's Spotify re-authorization complete", self.name)
        return True

    def _new_client(self) -> spotipy.Spotify:
        """
        With its own session, spotipy turns every 429 and 5xx into a made-up 429
        that has lost the Retry-After header. A plain session keeps the real one.
        """
        return spotipy.Spotify(auth_manager=self.oauth, requests_timeout=10, requests_session=requests.Session())

    def connect(self) -> bool:
        """
        Gets a working Spotify client from the saved login, refreshing its
        access token if that has expired.

        Returns:
            Whether there's a usable client. If not, needs_reauth says whether
            that takes a new login, or just another try later.
        """
        self.oauth = self._new_oauth_manager()
        try:
            token_info = self._get_cached_token()
        except (requests.exceptions.RequestException, SpotifyOauthError) as e:
            if getattr(e, 'error', None) == 'invalid_grant':
                logger.error(
                    "%s's Spotify refresh token has expired or been revoked (invalid_grant) — "
                    "re-authorization required, see README's 'Logging back in to Spotify' section",
                    self.name,
                )
                self.needs_reauth = True
            else:
                logger.error("OAuth failed for %s: %s", self.name, e)
            return False

        if not token_info and sys.stdin.isatty():
            token_info = self._log_in_from_terminal()
        if not token_info:
            logger.error("%s has no saved Spotify login, so one is needed", self.name)
            self.needs_reauth = True
            return False

        self._use_token(token_info)
        logger.info("%s's Spotify access_token granted", self.name)
        return True

    def _use_token(self, token_info: Dict[str, Any]) -> None:
        self.token = token_info['access_token']
        self.token_expires_at = token_info.get('expires_at')
        self.needs_reauth = False
        self.sp = self._new_client()

    def _get_cached_token(self) -> Optional[Dict[str, Any]]:
        """The saved token, refreshed if needed. Tries a few times, unless the network was already down."""
        attempts = 3 if self.network_ok else 1
        for attempt in range(1, attempts + 1):
            try:
                token_info = self.oauth.get_cached_token()
                self.note_network(True)
                return token_info
            except (requests.exceptions.RequestException, SpotifyOauthError) as e:
                if self._is_refused(e):
                    raise
                if attempt == attempts:
                    if isinstance(e, NETWORK_ERRORS):
                        self.note_network(False)
                    raise
                wait = backoff(attempt - 1)
                logger.warning("OAuth %s — retrying in %.1fs", type(e).__name__, wait)
                time.sleep(wait)
        return None

    @staticmethod
    def _is_refused(e: Exception) -> bool:
        """Whether Spotify turned the login itself down, so that trying again can't help."""
        response = getattr(e, 'response', None)
        return getattr(e, 'error', None) == 'invalid_grant' or response is not None and 400 <= response.status_code < 500

    def note_network(self, is_up: bool) -> None:
        if is_up != self.network_ok:
            logger.warning("Network %s for %s", "restored" if is_up else "offline", self.name)
        self.network_ok = is_up

    def _log_in_from_terminal(self) -> Optional[Dict[str, Any]]:
        print(self.oauth.get_authorize_url())
        response = input("Paste the above link into your browser, then paste the redirect url here: ")
        code = self.oauth.parse_response_code(response)
        if not code:
            return None
        print("Found Spotify auth code in Request URL! Trying to get valid access token...")
        token_info = self.oauth.get_access_token(code)
        self._stamp_obtained()
        return token_info

    def keep_fresh(self) -> None:
        """
        Refresh token proactively when close to expiry.

        Once a refresh attempt has hit invalid_grant (self.needs_reauth), the
        refresh token is dead until a human completes re-authorization — skip
        further calls instead of hammering Spotify's token endpoint every tick.
        """
        if self.needs_reauth:
            return
        if self.token_expires_at and time.time() < self.token_expires_at - FRESHNESS_MARGIN_SECONDS:
            return
        self.connect()
