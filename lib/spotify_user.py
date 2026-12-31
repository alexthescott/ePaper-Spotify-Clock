import functools
import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple, Union

import requests
from requests.exceptions import ReadTimeout
import spotipy
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOauthError

from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.json_io import LocalJsonIO

spotify_logger = logging.getLogger('spotipy.client')

# Spotify caps refresh tokens at 180 days from the moment of original
# authorization; refreshing the access token does not reset this clock.
# See: https://developer.spotify.com/blog/2026-06-18-refresh-token-expiration
REFRESH_TOKEN_LIFETIME_DAYS = 180

# Sentinel distinguishing "the API call itself failed" from a legitimate
# `None` response (e.g. current_user_playing_track() returns None when
# nothing is currently playing, which is not a failure).
_FETCH_FAILED = object()

# How often to look for a new song, while one is playing and while none is.
# Spotify can't tell us when one starts, so asking is the only way. It doesn't
# publish its limits, but this is at most about 2,400 requests a day.
SONG_CHECK_SECONDS = 30
IDLE_CHECK_SECONDS = 60


def _retry_with_backoff(
    exceptions: Tuple[type, ...],
    attempts: int = 3,
    base: float = 1.0,
    cap: float = 16.0,
):
    """
    Retry decorator with exponential backoff and jitter.

    Backs off on 5xx and re-raises 4xx immediately. That includes 429s, where the
    wait Spotify asks for can be hours: see SpotifyUser._note_rate_limit.
    Catches network-level errors listed in `exceptions` (e.g., ReadTimeout, ConnectionError).
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            last = None
            for i in range(attempts):
                try:
                    return fn(*args, **kwargs)
                except SpotifyException as e:
                    last = e
                    if 500 <= (e.http_status or 0) < 600:
                        wait = min(cap, base * (2 ** i)) + random.uniform(0, 1)
                    else:
                        raise
                except exceptions as e:
                    last = e
                    wait = min(cap, base * (2 ** i)) + random.uniform(0, 1)
                if i < attempts - 1:
                    logger.warning("retrying %s after %.1fs (%s)", fn.__name__, wait, type(last).__name__)
                    time.sleep(wait)
            raise last
        return wrapper
    return deco


def get_time_from_timedelta(td: timedelta) -> Tuple[int, int]:
    """ 
    Determine time since last played in terms of hours and minutes from timedelta. 

    Args:
        td (timedelta): The timedelta object.

    Returns:
        Tuple[int, int]: The hours and minutes since last played.
    """
    hours = td.days * 24 + td.seconds // 3600
    minutes = (td.seconds % 3600) // 60
    return hours, minutes

def get_time_since_played(hours: int, minutes: int) -> str:
    """ 
    Get str representation of time since last played.

    Args:
        hours (int): hours since last played
        minutes (int): minutes since last played

    Returns:
        str: "is listening to" or "# ___ ago"
    """
    if hours == 0:
        return "is listening to" if minutes <= 4 else f"{minutes - (minutes % 5)} minutes ago"
    elif hours < 24:
        return f"{hours} hour{'s' if hours > 1 else ''} ago"
    else:
        days = hours // 24
        return f"{days} day{'s' if days > 1 else ''} ago"

class SpotifyUser:
    """ 
    Class to handle Spotify User Information needed for Clock()
    """
    # Shared: Spotify counts all requests from one developer account together
    limited_until: float = 0.0

    def __init__(self, name: str = "CHANGE_ME", single_user: bool = False, main_user: bool = True, connect: bool = True):
        self.ds = display_settings
        self.scope = "user-read-private user-read-recently-played user-read-playback-state user-read-currently-playing"
        self.redirect_uri = 'http://127.0.0.1:8080/callback'
        self.single_user = single_user
        self.main_user = main_user
        self.spot_client_id = ''
        self.spot_client_secret = ''
        self.cache = 'cache/.authcache1' if self.main_user else 'cache/.authcache2'
        self.meta_path = self.cache + '.meta.json'
        self.name = name
        self.oauth = None
        self.oauth_token_info = None
        self.token = None
        self.token_expires_at: Optional[float] = None
        self.token_obtained_at: Optional[float] = self._load_token_obtained_at()
        self.needs_reauth: bool = False
        self.sp = None
        self.playing_uri: Optional[str] = None
        self.song_ends_at: Optional[float] = None
        self.last_heard_at: float = 0.0
        self.is_podcast: bool = False  # whether get_spotipy_info last returned one
        self.shows_listening: bool = False  # whether the screen says "is listening to"
        self._last_context: Tuple[Optional[str], str] = (None, "")
        self.dt = None
        self.ctx_io = LocalJsonIO()
        self._network_ok: bool = True
        self.right_side = (self.single_user and self.ds.album_art_right_side) or not self.single_user and not self.main_user
        logger.info("User: %s Right Side: %s", self.name, self.right_side)
        self.load_credentials()
        if connect and not self.update_spotipy_token():
            logger.error("Spotify token init failed for %s — will retry in tick loop", self.name)

    def load_credentials(self):
        """
        Load display settings from config/display_settings.json
        """
        with open('config/keys.json', 'r', encoding='utf-8') as f:
            credentials = json.load(f)
            self.spot_client_id = credentials['spot_client_id_me'] if self.main_user else credentials['spot_client_id_you']
            self.spot_client_secret = credentials['spot_client_secret_me'] if self.main_user else credentials['spot_client_secret_you']

    def _new_oauth_manager(self) -> spotipy.oauth2.SpotifyOAuth:
        return spotipy.oauth2.SpotifyOAuth(
            client_id=self.spot_client_id,
            client_secret=self.spot_client_secret,
            redirect_uri=self.redirect_uri,
            scope=self.scope,
            cache_handler=spotipy.CacheFileHandler(cache_path=self.cache),
            requests_timeout=10,
            open_browser=False,
        )

    def reauth_manager(self) -> spotipy.oauth2.SpotifyOAuth:
        """
        OAuth manager for logging in from a phone. Always shows Spotify's
        consent page, so whoever scans can see and switch the account.
        """
        manager = self._new_oauth_manager()
        manager.redirect_uri = self.ds.reauth_page
        manager.show_dialog = True
        return manager

    def _load_token_obtained_at(self) -> Optional[float]:
        try:
            with open(self.meta_path, 'r', encoding='utf-8') as f:
                return json.load(f).get('refresh_token_obtained_at')
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None

    def _stamp_token_obtained(self) -> None:
        """
        Records that a brand-new refresh token was just issued. Only call this
        after a real authorization-code exchange — ordinary access-token
        refreshes don't reset Spotify's 180-day refresh-token clock, so
        stamping there would understate how soon re-auth is actually needed.
        """
        self.token_obtained_at = time.time()
        tmp_path = self.meta_path + '.tmp'
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump({'refresh_token_obtained_at': self.token_obtained_at}, f)
            os.replace(tmp_path, self.meta_path)
        except OSError as e:
            logger.error("Failed to record token issue date for %s: %s", self.name, e)

    def pick_up_reauth(self) -> None:
        """
        Notices when a login (lib/spotify_reauth.py, on another thread or in
        another process) has stored a new grant, and switches over to it.
        """
        obtained_at = self._load_token_obtained_at()
        if obtained_at is None or obtained_at == self.token_obtained_at:
            return
        logger.info("New Spotify authorization found for %s", self.name)
        self.token_obtained_at = obtained_at
        self.needs_reauth = False
        self.update_spotipy_token()

    def days_until_reauth_required(self) -> Optional[int]:
        """
        Days left on the refresh token's 180-day lifetime, or None if the
        original grant date isn't known yet (true until the next full
        re-authorization stamps it — see _stamp_token_obtained).
        """
        if self.token_obtained_at is None:
            return None
        remaining = self.token_obtained_at + REFRESH_TOKEN_LIFETIME_DAYS * 86400 - time.time()
        return max(0, int(remaining // 86400))

    def complete_reauth(self, code: str) -> bool:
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
        self.token = token_info['access_token']
        self.token_expires_at = token_info.get('expires_at')
        self._stamp_token_obtained()
        self.needs_reauth = False
        self.sp = self._new_client()
        logger.info("%s's Spotify re-authorization complete", self.name)
        return True

    def _new_client(self) -> spotipy.Spotify:
        """
        With its own session, spotipy turns every 429 and 5xx into a made-up 429
        that has lost the Retry-After header. A plain session keeps the real one.
        """
        return spotipy.Spotify(auth_manager=self.oauth, requests_timeout=10, requests_session=requests.Session())

    @staticmethod
    def _note_rate_limit(e: SpotifyException) -> None:
        """If Spotify said to slow down, stops all requests for as long as it asked."""
        if e.http_status != 429:
            return
        try:
            wait = max(1, int((e.headers or {}).get('Retry-After')))
        except (TypeError, ValueError):
            wait = 60
        SpotifyUser.limited_until = time.time() + wait
        logger.warning("Spotify asked us to slow down, so no requests for %d seconds", wait)

    @staticmethod
    def is_rate_limited() -> bool:
        return time.time() < SpotifyUser.limited_until

    def check_song(self) -> Tuple[bool, Optional[float]]:
        """
        One quick look at what's playing, between screen refreshes.

        Returns:
            Tuple[bool, Optional[float]]:
                changed: whether something is playing that the screen doesn't show
                next_check: seconds until it's worth looking again, or None if
                    that takes a new login
        """
        if not self.sp and not self.needs_reauth:
            self.update_spotipy_token()  # started without a network
        if self.needs_reauth:
            return False, None
        if not self.sp:
            return False, IDLE_CHECK_SECONDS
        if self.is_rate_limited():
            return False, SpotifyUser.limited_until - time.time()
        self._ensure_fresh_token()
        spotify_logger.disabled = True
        try:
            playing = self._ask_whats_playing()
        except SpotifyException as e:
            self._note_rate_limit(e)
            return False, SONG_CHECK_SECONDS
        except Exception as e:
            logger.info("Song check for %s failed: %s", self.name, type(e).__name__)
            return False, SONG_CHECK_SECONDS
        finally:
            spotify_logger.disabled = False
        shown = self.playing_uri
        self._note_playing(playing)
        is_playing = self.song_ends_at is not None
        return is_playing and (self.playing_uri != shown or not self.shows_listening), self.next_song_check()

    def _ask_whats_playing(self) -> Optional[Dict[str, Any]]:
        """
        What's playing now, podcasts included. Spotify leaves those out unless
        asked, and has been known to name an episode's type but not the episode,
        so then the fuller player endpoint gets a try.
        """
        playing = self.sp.currently_playing(additional_types="track,episode")
        if playing and not playing.get('item') and playing.get('currently_playing_type') == 'episode':
            return self.sp.current_playback(additional_types="track,episode") or playing
        return playing

    def _note_playing(self, playing: Optional[Dict[str, Any]]) -> None:
        """Remembers which song is playing and when it should end."""
        item = (playing or {}).get('item')
        if not item or not playing.get('is_playing', True):
            self.song_ends_at = None  # but keep the uri: resuming soon after a pause isn't a change
            return
        self.playing_uri = item.get('uri')
        self.last_heard_at = time.time()
        left = (item.get('duration_ms') or 0) - (playing.get('progress_ms') or 0)
        self.song_ends_at = time.time() + max(left, 0) / 1000

    def next_song_check(self) -> Optional[float]:
        """Seconds until the next check_song: just after the song should end, if that's sooner."""
        if self.needs_reauth:
            return None
        if self.song_ends_at is None:
            return IDLE_CHECK_SECONDS
        return min(SONG_CHECK_SECONDS, max(self.song_ends_at - time.time(), 0) + 2)

    def update_spotipy_token(self):
        """
        Updates Spotify Token from self.oauth if token_info is stale.

        Retries with exponential backoff on transient OAuth/network errors. Returns
        True if a usable Spotify client is available afterward, False otherwise.
        """
        self.oauth = self._new_oauth_manager()

        self.oauth_token_info = None
        attempts = 3 if self._network_ok else 1
        _net_fail = False
        for attempt in range(attempts):
            try:
                self.oauth_token_info = self.oauth.get_cached_token()
                if not self._network_ok:
                    logger.info("Network restored for %s (OAuth)", self.name)
                self._network_ok = True
                break
            except requests.exceptions.HTTPError as e:
                if e.response is not None and 400 <= e.response.status_code < 500:
                    logger.error("OAuth 4xx — credentials likely invalid: %s", e)
                    return False
                wait = min(16.0, 2.0 ** attempt) + random.uniform(0, 1)
                logger.warning("OAuth HTTPError %s — retrying in %.1fs", e, wait)
                time.sleep(wait)
            except (requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout, SpotifyOauthError) as e:
                if isinstance(e, SpotifyOauthError) and getattr(e, 'error', None) == 'invalid_grant':
                    logger.error(
                        "%s's Spotify refresh token has expired or been revoked (invalid_grant) — "
                        "re-authorization required, see README's 'Logging back in to Spotify' section",
                        self.name,
                    )
                    self.needs_reauth = True
                    return False
                _net_fail = isinstance(e, (requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout))
                if self._network_ok:
                    wait = min(16.0, 2.0 ** attempt) + random.uniform(0, 1)
                    logger.warning("OAuth %s — retrying in %.1fs", type(e).__name__, wait)
                    time.sleep(wait)
        else:
            if _net_fail:
                if self._network_ok:
                    logger.warning("Flagging network offline for %s", self.name)
                self._network_ok = False
            logger.error("OAuth failed after %d attempt(s) for %s", attempts, self.name)
            return False

        if self.oauth_token_info:
            self.token = self.oauth_token_info['access_token']
            self.token_expires_at = self.oauth_token_info.get('expires_at')
        elif sys.stdin.isatty():
            auth_url = self.oauth.get_authorize_url()
            print(auth_url)
            response = input("Paste the above link into your browser, then paste the redirect url here: ")
            code = self.oauth.parse_response_code(response)
            if code:
                print("Found Spotify auth code in Request URL! Trying to get valid access token...")
                token_info = self.oauth.get_access_token(code)
                self.token = token_info['access_token']
                self.token_expires_at = token_info.get('expires_at')
                self._stamp_token_obtained()
        else:
            logger.error("%s has no saved Spotify login, so one is needed", self.name)
            self.needs_reauth = True
            return False

        if not self.token:
            return False

        self.needs_reauth = False
        self.sp = self._new_client()
        logger.info("%s's Spotify access_token granted", self.name)
        return True

    def _ensure_fresh_token(self) -> None:
        """
        Refresh token proactively when within 2 minutes of expiry.

        Once a refresh attempt has hit invalid_grant (self.needs_reauth), the
        refresh token is dead until a human completes re-authorization — skip
        further calls instead of hammering Spotify's token endpoint every tick.
        """
        if self.needs_reauth:
            return
        if self.token_expires_at and time.time() < self.token_expires_at - 120:
            return
        self.update_spotipy_token()

    def get_spotipy_info(self) -> Tuple[str, str, str, str, str, Optional[str], str]:
        """
        What the screen should show. See _get_spotipy_info.
        """
        info = self._get_spotipy_info()
        self.shows_listening = "is listening to" in info[2]
        return info

    def _get_spotipy_info(self) -> Tuple[str, str, str, str, str, Optional[str], str]:
        """ 
        Return Spotify Listening Information from Spotify AUTH Token.

        Returns:
            Tuple[str, str, str, str, str, Optional[str], str]: 
                track_name: track name to be displayed
                artist_name: artist name to be displayed
                time_passed: used to calculate time since played, or if currently playing
                context_type: used to determine context icon -> pulled from get_context_from_json()
                context_name: context name to be displayed -> pulled from get_context_from_json()
                track_image_link: link to the track image
                album_name: name of the album
        """
        if not self.sp and not self.needs_reauth:
            # Startup couldn't get a token, e.g. booted before Wi-Fi was up
            self.update_spotipy_token()
        if not self.sp:
            logger.error("%s's SpotipyObject Never Created", self.name)
            return "Not Available", "Failed to get Spotify Data", "", "Failed", "Failed", None, "Failed"
        self.dt = datetime.now()
        recent = self.get_recent_track()
        if recent is _FETCH_FAILED:
            old_context = self.ctx_io.read_json_ctx(self.right_side)
            return self.get_stored_json_info(old_context)
        self._note_playing(recent)

        if recent and recent['item']:
            return self.get_currently_playing_info(recent)
        else:
            # Nothing currently playing — fall back to play history rather
            # than stale stored context.
            return self.get_recently_played_info()

    @_retry_with_backoff((ReadTimeout, requests.exceptions.ConnectionError))
    def _fetch_current_user_playing_track(self) -> Optional[Dict[str, Any]]:
        return self._ask_whats_playing()

    def get_recent_track(self) -> Optional[Dict[str, Any]]:
        """
        Tries to get the currently playing track for the user.

        Proactively refreshes the token if it's near expiry. On 401, refreshes once and
        retries. Network errors and transient 5xx are handled by the retry decorator.

        Returns None if nothing is currently playing (a legitimate Spotify API
        response) — caller falls back to recently-played history. Returns the
        _FETCH_FAILED sentinel if the API call itself could not be completed —
        caller falls back to stale stored context instead.
        """
        if not self.sp:
            return _FETCH_FAILED
        self._ensure_fresh_token()
        if self.needs_reauth or self.is_rate_limited():
            return _FETCH_FAILED
        spotify_logger.disabled = True
        try:
            if not self._network_ok:
                # Single probe — no retries — when we know the network is down.
                result = self._ask_whats_playing()
                self._network_ok = True
                logger.info("Network restored for %s", self.name)
                return result
            result = self._fetch_current_user_playing_track()
            self._network_ok = True
            return result
        except SpotifyException as e:
            self._note_rate_limit(e)
            if e.http_status == 401:
                self.update_spotipy_token()
                try:
                    return self._fetch_current_user_playing_track()
                except Exception as inner:
                    logger.error("Retry after 401 failed for %s: %s", self.name, inner)
                    return _FETCH_FAILED
            logger.error("SpotifyException for %s: %s", self.name, e)
            return _FETCH_FAILED
        except (requests.exceptions.ConnectionError, requests.exceptions.ReadTimeout) as e:
            logger.error("Failed to get current track for %s: %s", self.name, e)
            if self._network_ok:
                logger.warning("Flagging network offline for %s", self.name)
                self._network_ok = False
            return _FETCH_FAILED
        except Exception as e:
            logger.error("Failed to get current track for %s: %s", self.name, e)
            return _FETCH_FAILED
        finally:
            spotify_logger.disabled = False

    def get_currently_playing_info(self, recent: Dict[str, Any]) -> Tuple[str, str, str, str, str, Optional[str], str]:
        """
        Extracts the currently playing information from the given recent track data.

        Args:
            recent (Dict[str, Any]): The recent track data.

        Returns:
            Tuple[str, str, str, str, str, Optional[str], str]: 
                track_name: track name to be displayed
                artist_name: artist name to be displayed
                time_passed: used to calculate time since played, or if currently playing
                context_type: used to determine context icon
                context_name: context name to be displayed
                track_image_link: link to the track image
                album_name: name of the album
        """
        self.is_podcast = recent['item'].get('type') == 'episode'
        context_type, context_name = self.get_context_from_json(recent)
        time_passed = " is listening to"
        track_name, timestamp = recent['item']['name'], recent["timestamp"]
        if self.is_podcast:
            artist_name = (recent['item'].get('show') or {}).get('name') or ""
            # Spotify's history has no podcasts, so what's saved here is all there is
            # once this ends. Its timestamp is when the episode was started or paused.
            if recent.get('is_playing', True):
                timestamp = int(time.time() * 1000)
        else:
            artist_name = ', '.join(artist['name'] for artist in recent['item']['artists'])
        track_image_link, album_name = self.get_track_image_and_album(recent)
        current_info = self.create_current_info(timestamp, context_type, context_name, time_passed, track_name, artist_name, track_image_link, album_name)
        self.ctx_io.write_json_ctx(current_info, self.right_side)
        logger.info("%s: %s, %s by %s playing from from %s %s", self.name, time_passed, track_name, artist_name, context_name, context_type)
        return track_name, artist_name, time_passed, context_type, context_name, track_image_link, album_name

    def get_track_image_and_album(self, recent: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
        """
        Extracts the track image URL and album name from the given recent track data.

        Args:
            recent (Dict[str, Any]): The recent track data.

        Returns:
            Tuple[Optional[str], Optional[str]]: 
                track_image_link: link to the track image, or None if not a single user
                album_name: name of the album, or None if not a single user
        """
        if self.single_user:
            return self._get_album_art_and_name(recent['item'])
        return None, None

    @staticmethod
    def _get_album_art_and_name(track: Dict[str, Any]) -> Tuple[Optional[str], str]:
        """
        Returns a track's cover link and album name. Local files have no cover,
        and no album name either when the file isn't tagged with one. For a
        podcast episode, its show stands in for the album.
        """
        if track.get('type') == 'episode':
            show = track.get('show') or {}
            images = track.get('images') or show.get('images') or []
            return images[0]['url'] if images else None, show.get('name') or ""
        album = track.get('album') or {}
        images = album.get('images') or []
        return images[0]['url'] if images else None, album.get('name') or ""

    def create_current_info(self, unix_timestamp: int, context_type: str, context_name: str, time_passed: str, track_name: str, artist_name: str, track_image_link: Optional[str], album_name: Optional[str]) -> Dict[str, Union[int, str, Optional[str]]]:
        """
        Creates a dictionary with the currently playing information.

        Args:
            unix_timestamp (int): The timestamp of the track.
            context_type (str): The type of the context.
            context_name (str): The name of the context.
            time_passed (str): The time passed since the track started playing.
            track_name (str): The name of the track.
            artist_name (str): The name of the artist.
            track_image_link (Optional[str]): The link to the track image.
            album_name (Optional[str]): The name of the album.

        Returns:
            Dict[str, Union[int, str, Optional[str]]]: A dictionary with the currently playing information.
        """
        return {
            "unix_timestamp": unix_timestamp,
            "podcast": self.is_podcast,
            "context_type": context_type, 
            "context_name": context_name, 
            "time_passed": time_passed, 
            "track_name": track_name, 
            "artist_name": artist_name, 
            "track_image_link": track_image_link, 
            "album_name": album_name
        }

    def get_recently_played_info(self) -> Tuple[str, str, str, str, str, Optional[str], str]:
        """
        Gets the recently played track information for the user.
        If the track is not found or the stored timestamp is newer, it returns the stored information.
        Otherwise, it returns the track information from the recent track data.

        Returns:
            Tuple[str, str, str, str, str, Optional[str], str]: The recently played track
                information, or the stale stored context if the API call failed.
        """
        recent = self.get_recently_played_track()
        if recent is None:
            return self.get_stored_json_info(self.ctx_io.read_json_ctx(self.right_side))

        cursors = recent.get('cursors') or {}
        after = cursors.get('after')
        if after is None:
            logger.info("No 'cursors.after' for %s — using stored context", self.name)
            return self.get_stored_json_info(self.ctx_io.read_json_ctx(self.right_side))
        unix_timestamp = int(after)
        old_context = self.ctx_io.read_json_ctx(self.right_side)

        if old_context and 'unix_timestamp' in old_context and old_context['unix_timestamp'] > unix_timestamp:
            return self.get_stored_json_info(old_context)

        return self.get_track_info_from_recent(recent, unix_timestamp)

    @_retry_with_backoff((ReadTimeout, requests.exceptions.ConnectionError))
    def _fetch_recently_played(self) -> Optional[Dict[str, Any]]:
        return self.sp.current_user_recently_played(1)

    def get_recently_played_track(self) -> Optional[Dict[str, Any]]:
        """
        Tries to get the most recently played track for the user.

        On any 401, refreshes the token once and retries. Network errors and 5xx are
        absorbed by the retry decorator. Returns None on unrecoverable failure so the
        caller can fall back to stored context instead of crashing the loop.
        """
        if not self.sp or self.is_rate_limited():
            return None
        self._ensure_fresh_token()
        spotify_logger.disabled = True
        try:
            return self._fetch_recently_played()
        except SpotifyException as e:
            self._note_rate_limit(e)
            if e.http_status == 401:
                self.update_spotipy_token()
                try:
                    return self._fetch_recently_played()
                except Exception as inner:
                    logger.error("Retry after 401 failed for %s: %s", self.name, inner)
                    return None
            logger.error("SpotifyException for %s: %s", self.name, e)
            return None
        except Exception as e:
            logger.error("Failed to get recently played for %s: %s", self.name, e)
            return None
        finally:
            spotify_logger.disabled = False

    def get_track_info_from_recent(self, recent: Dict[str, Any], unix_timestamp: int) -> Tuple[str, str, str, str, str, str, str]:
        """
        Extracts the track information from the given recent track data.

        Args:
            recent (Dict[str, Any]): The recent track data.
            unix_timestamp (int): The timestamp of the track.

        Returns:
            Tuple[str, str, str, str, str, str, str]: 
                track_name: track name to be displayed
                artist_name: artist name to be displayed
                time_passed: used to calculate time since played, or if currently playing
                context_type: used to determine context icon
                context_name: context name to be displayed
                track_image_link: link to the track image
                album_name: name of the album
        """
        tracks = recent.get("items") or []
        if not tracks:
            logger.info("No recently played items for %s — using stored context", self.name)
            return self.get_stored_json_info(self.ctx_io.read_json_ctx(self.right_side))
        self.is_podcast = False
        track = tracks[0]
        track_name, artists = track['track']['name'], track['track']['artists']
        track_image_link, album_name = self._get_album_art_and_name(track['track'])
        artist_name = ', '.join(artist['name'] for artist in artists)
        last_timestamp = track['played_at']
        timestamp = datetime.strptime(last_timestamp, '%Y-%m-%dT%H:%M:%S.%fZ')
        hours_passed, minutes_passed = get_time_from_timedelta(self.dt.utcnow() - timestamp)
        time_passed = get_time_since_played(hours_passed, minutes_passed)
        context_type, context_name = self.get_context_from_json(track)
        current_info = self.create_current_info(unix_timestamp, context_type, context_name, time_passed, track_name, artist_name, track_image_link, album_name)
        self.ctx_io.write_json_ctx(current_info, self.right_side)
        logger.info("%s: %s, %s by %s playing from from %s %s", self.name, time_passed, track_name, artist_name, context_name, context_type)
        return track_name, artist_name, time_passed, context_type, context_name, track_image_link, album_name

    def get_context_from_json(self, track_json: Dict[str, Any]) -> Tuple[str, str]:
        """
        Returns Spotify Context info.

        Args:
            track_json (Dict[str, Any]): The track data to be parsed.

        Returns:
            Tuple[str, str]: 
                context_type: Either a playlist, artist, or album.
                context_name: Context name to be displayed.
        """
        context_type, context_name = "", ""
        context_json = track_json.get('context')
        item = track_json.get('item') or {}
        if item.get('type') == 'episode' and (not context_json or context_json['type'] == 'show'):
            return "show", (item.get('show') or {}).get('name') or ""

        if context_json:
            context_type = context_json['type']
            context_uri = context_json['uri']
        else:
            context_type = "album"
            track_info = track_json.get('track') or track_json.get('item')
            album = track_info.get('album') or {}
            context_uri = album.get('uri')
            if not context_uri:  # local files aren't in Spotify's catalog, so there's nothing to look up
                return context_type, album.get('name') or ""

        context_fetchers = {
            'playlist': self.sp.playlist,
            'album': self.sp.album,
            'artist': self.sp.artist
        }

        fetcher = context_fetchers.get(context_type)

        if self._last_context[0] == context_uri:  # the same playlist, song after song
            return context_type, self._last_context[1]

        if fetcher and not self.is_rate_limited():
            spotify_logger.disabled = True
            try:
                context_name = fetcher(context_uri)['name']
                self._last_context = (context_uri, context_name)
            except SpotifyException as e:
                self._note_rate_limit(e)
                if context_type == 'playlist' and 400 <= (e.http_status or 0) < 500 and e.http_status != 429:
                    context_name = "DJ"  # the one playlist Spotify won't describe
                    self._last_context = (context_uri, context_name)
            except (ReadTimeout, requests.exceptions.ConnectionError) as e:
                logger.warning("Context fetch for %s timed out: %s", context_type, type(e).__name__)
            finally:
                spotify_logger.disabled = False
        elif context_type == 'collection':
            context_name = "Liked Songs"

        return context_type, context_name

    def get_stored_json_info(self, context_json: Dict[str, Any]) -> Tuple[str, str, str, str, str, Optional[str], str]:
        """
        Retrieves information from a stored JSON context.

        Args:
            context_json (Dict[str, Any]): The JSON context containing the stored information.

        Returns:
            Tuple[str, str, str, str, str, Optional[str], str]: 
                track_name: The name of the track.
                artist_name: The name of the artist.
                time_passed: The time passed since the track was played.
                context_type: The type of context.
                context_name: The name of the context.
                track_image_link: The link to the track's image.
                album_name: The name of the album.
        """
        logger.info("Using stored context for %s", self.name)
        if not context_json:
            return "Not Available", "Failed to get Spotify Data", "", "Failed", "Failed", None, "Failed"

        self.is_podcast = context_json.get('podcast', False)
        track_name = context_json['track_name']
        artist_name = context_json['artist_name']
        context_type = context_json['context_type']
        context_name = context_json['context_name']
        track_image_link = context_json['track_image_link']
        album_name = context_json['album_name']

        dt_object = datetime.utcfromtimestamp(context_json['unix_timestamp'] / 1000)
        dt_object_str = dt_object.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
        timestamp = datetime.strptime(dt_object_str, '%Y-%m-%dT%H:%M:%S.%fZ')

        hours_passed, minutes_passed = get_time_from_timedelta(self.dt.utcnow() - timestamp)
        time_passed = get_time_since_played(hours_passed, minutes_passed)

        return track_name, artist_name, time_passed, context_type, context_name, track_image_link, album_name
