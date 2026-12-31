import json
import logging
import os
import random
import sys
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

import requests
from requests.exceptions import ReadTimeout
import spotipy
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOauthError

from lib.album_art import COVER_SIZE
from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.json_io import LocalJsonIO

spotify_logger = logging.getLogger('spotipy.client')

# Spotify caps refresh tokens at 180 days from the moment of original
# authorization; refreshing the access token does not reset this clock.
# See: https://developer.spotify.com/blog/2026-06-18-refresh-token-expiration
REFRESH_TOKEN_LIFETIME_DAYS = 180

# Sentinel distinguishing "the API call itself failed" from a legitimate
# `None` response (Spotify answers None when nothing is currently playing,
# which is not a failure).
_FETCH_FAILED = object()

# How often to look for a new song, while one is playing and while none is.
# Spotify can't tell us when one starts, so asking is the only way. It doesn't
# publish its limits, but this is at most about 2,400 requests a day.
SONG_CHECK_SECONDS = 30
IDLE_CHECK_SECONDS = 60

LISTENING = " is listening to"


class Listening(NamedTuple):
    """What someone is listening to or last heard, as it's shown on the screen."""
    track_name: str
    artist_name: str
    time_passed: str  # " is listening to" or "5 minutes ago"
    context_type: str  # which icon to show: a playlist, artist, album, collection or show
    context_name: str
    image_link: Optional[str]
    album_name: Optional[str]


UNAVAILABLE = Listening("Not Available", "Failed to get Spotify Data", "", "Failed", "Failed", None, "Failed")

NETWORK_ERRORS = (ReadTimeout, requests.exceptions.ConnectionError)


def _backoff(retries: int) -> float:
    """Seconds to wait before trying again: longer each time, and never quite the same."""
    return min(16.0, 2.0 ** retries) + random.uniform(0, 1)


def _ask_patiently(ask: Callable[[], Any], attempts: int = 3) -> Any:
    """
    Asks Spotify something, trying again after network errors and 5xx replies.

    Re-raises 4xx immediately. That includes 429s, where the wait Spotify asks
    for can be hours: see SpotifyUser._note_rate_limit.
    """
    for retries in range(attempts):
        try:
            return ask()
        except (SpotifyException, *NETWORK_ERRORS) as e:
            is_final = isinstance(e, SpotifyException) and not 500 <= (e.http_status or 0) < 600
            if is_final or retries == attempts - 1:
                raise
            wait = _backoff(retries)
            logger.warning("Retrying Spotify after %.1fs (%s)", wait, type(e).__name__)
            time.sleep(wait)


def describe_age(seconds: float) -> str:
    """How long ago something was played, as shown next to a user's name."""
    minutes = max(int(seconds // 60), 0)
    if minutes < 5:
        return LISTENING.strip()
    if minutes < 60:
        return f"{minutes - minutes % 5} minutes ago"
    hours = minutes // 60
    count, unit = (hours, "hour") if hours < 24 else (hours // 24, "day")
    return f"{count} {unit}{'s' if count > 1 else ''} ago"


class SpotifyUser:
    """One person's Spotify login, and what they're listening to."""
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
        self.ctx_io = LocalJsonIO()
        self._network_ok: bool = True
        self.right_side = (self.single_user and self.ds.album_art_right_side) or not self.single_user and not self.main_user
        logger.info("User: %s Right Side: %s", self.name, self.right_side)
        self.load_credentials()
        if connect and not self.update_spotipy_token():
            logger.error("Spotify token init failed for %s — will retry in tick loop", self.name)

    def load_credentials(self) -> None:
        whose = 'me' if self.main_user else 'you'
        with open('config/keys.json', 'r', encoding='utf-8') as f:
            credentials = json.load(f)
        self.spot_client_id = credentials[f'spot_client_id_{whose}']
        self.spot_client_secret = credentials[f'spot_client_secret_{whose}']

    # ---- Logging in --------------------------------------------------------------------------------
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
        except (json.JSONDecodeError, OSError):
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
        self._stamp_token_obtained()
        self._use_token(token_info)
        logger.info("%s's Spotify re-authorization complete", self.name)
        return True

    def _new_client(self) -> spotipy.Spotify:
        """
        With its own session, spotipy turns every 429 and 5xx into a made-up 429
        that has lost the Retry-After header. A plain session keeps the real one.
        """
        return spotipy.Spotify(auth_manager=self.oauth, requests_timeout=10, requests_session=requests.Session())

    # ---- Noticing new songs ------------------------------------------------------------------------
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

    def update_spotipy_token(self) -> bool:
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
        attempts = 3 if self._network_ok else 1
        for attempt in range(1, attempts + 1):
            try:
                token_info = self.oauth.get_cached_token()
                self._note_network(True)
                return token_info
            except (requests.exceptions.RequestException, SpotifyOauthError) as e:
                if self._is_refused(e):
                    raise
                if attempt == attempts:
                    if isinstance(e, NETWORK_ERRORS):
                        self._note_network(False)
                    raise
                wait = _backoff(attempt - 1)
                logger.warning("OAuth %s — retrying in %.1fs", type(e).__name__, wait)
                time.sleep(wait)
        return None

    @staticmethod
    def _is_refused(e: Exception) -> bool:
        """Whether Spotify turned the login itself down, so that trying again can't help."""
        response = getattr(e, 'response', None)
        return getattr(e, 'error', None) == 'invalid_grant' or response is not None and 400 <= response.status_code < 500

    def _note_network(self, is_up: bool) -> None:
        if is_up != self._network_ok:
            logger.warning("Network %s for %s", "restored" if is_up else "offline", self.name)
        self._network_ok = is_up

    def _log_in_from_terminal(self) -> Optional[Dict[str, Any]]:
        print(self.oauth.get_authorize_url())
        response = input("Paste the above link into your browser, then paste the redirect url here: ")
        code = self.oauth.parse_response_code(response)
        if not code:
            return None
        print("Found Spotify auth code in Request URL! Trying to get valid access token...")
        token_info = self.oauth.get_access_token(code)
        self._stamp_token_obtained()
        return token_info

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

    # ---- What to show ----------------------------------------------------------------------------
    def get_spotipy_info(self) -> Listening:
        """What the user is listening to, or else what they last heard."""
        listening = self._find_listening()
        self.shows_listening = LISTENING.strip() in listening.time_passed
        return listening

    def _find_listening(self) -> Listening:
        if not self.sp and not self.needs_reauth:
            # Startup couldn't get a token, e.g. booted before Wi-Fi was up
            self.update_spotipy_token()
        if not self.sp:
            logger.error("%s's SpotipyObject Never Created", self.name)
            return UNAVAILABLE
        playing = self._request(self._ask_whats_playing)
        if playing is _FETCH_FAILED:
            return self._stored_listening()
        self._note_playing(playing)
        if playing and playing['item']:
            return self.get_currently_playing_info(playing)
        return self._recently_played()

    def _request(self, ask: Callable[[], Optional[Dict[str, Any]]]) -> Any:
        """
        Asks Spotify something, and returns its answer, or _FETCH_FAILED.

        Refreshes the access token when it's about to expire, and once more if
        Spotify says it has. Retries other trouble, unless the network was
        already down: then a single try is enough to notice that it's back.
        """
        self._ensure_fresh_token()
        if self.needs_reauth or self.is_rate_limited():
            return _FETCH_FAILED
        attempts = 3 if self._network_ok else 1
        spotify_logger.disabled = True
        try:
            try:
                answer = _ask_patiently(ask, attempts)
            except SpotifyException as e:
                if e.http_status != 401:
                    raise
                self.update_spotipy_token()
                answer = _ask_patiently(ask, attempts)
            self._note_network(True)
            return answer
        except SpotifyException as e:
            self._note_rate_limit(e)
            logger.error("SpotifyException for %s: %s", self.name, e)
        except NETWORK_ERRORS as e:
            logger.error("Failed to reach Spotify for %s: %s", self.name, e)
            self._note_network(False)
        except Exception as e:
            logger.error("Failed to ask Spotify for %s: %s", self.name, e)
        finally:
            spotify_logger.disabled = False
        return _FETCH_FAILED

    def get_currently_playing_info(self, playing: Dict[str, Any]) -> Listening:
        item, timestamp = playing['item'], playing['timestamp']
        self.is_podcast = item.get('type') == 'episode'
        if self.is_podcast:
            artist_name = (item.get('show') or {}).get('name') or ""
            # Spotify's history has no podcasts, so what's saved here is all there is
            # once this ends. Its timestamp is when the episode was started or paused.
            if playing.get('is_playing', True):
                timestamp = int(time.time() * 1000)
        else:
            artist_name = self._artist_names(item)
        return self._remember(self._describe(item, artist_name, LISTENING, playing), timestamp)

    def _recently_played(self) -> Listening:
        """The last song in Spotify's history, or what's stored if that's newer or all there is."""
        recent = self._request(lambda: self.sp.current_user_recently_played(1))
        if recent is _FETCH_FAILED or not recent:
            return self._stored_listening()
        played_until = (recent.get('cursors') or {}).get('after')
        if played_until is None:
            logger.info("No 'cursors.after' for %s — using stored context", self.name)
            return self._stored_listening()
        stored = self.ctx_io.read_json_ctx(self.right_side)
        if stored and stored.get('unix_timestamp', 0) > int(played_until):
            return self._stored_listening()
        return self.get_track_info_from_recent(recent, int(played_until))

    def get_track_info_from_recent(self, recent: Dict[str, Any], unix_timestamp: int) -> Listening:
        plays = recent.get('items') or []
        if not plays:
            logger.info("No recently played items for %s — using stored context", self.name)
            return self._stored_listening()
        self.is_podcast = False
        play = plays[0]
        played_at = datetime.strptime(play['played_at'], '%Y-%m-%dT%H:%M:%S.%fZ').replace(tzinfo=timezone.utc)
        age = describe_age(time.time() - played_at.timestamp())
        return self._remember(self._describe(play['track'], self._artist_names(play['track']), age, play), unix_timestamp)

    def _describe(self, item: Dict[str, Any], artist_name: str, time_passed: str, played: Dict[str, Any]) -> Listening:
        """item is a song or episode, and played is the reply it came in, which says what it was played from."""
        context_type, context_name = self.get_context_from_json(played)
        # Two users share the screen with no room for art
        image_link, album_name = self._get_album_art_and_name(item) if self.single_user else (None, None)
        return Listening(item['name'], artist_name, time_passed, context_type, context_name, image_link, album_name)

    @staticmethod
    def _artist_names(track: Dict[str, Any]) -> str:
        return ', '.join(artist['name'] for artist in track['artists'])

    @staticmethod
    def _get_album_art_and_name(item: Dict[str, Any]) -> Tuple[Optional[str], str]:
        """
        Returns a track's cover link and album name. Local files have no cover,
        and no album name either when the file isn't tagged with one. For a
        podcast episode, its show stands in for the album.
        """
        if item.get('type') == 'episode':
            album = item.get('show') or {}
            images = item.get('images') or album.get('images') or []
        else:
            album = item.get('album') or {}
            images = album.get('images') or []
        return SpotifyUser._smallest_that_fills_the_screen(images), album.get('name') or ""

    @staticmethod
    def _smallest_that_fills_the_screen(images: List[Dict[str, Any]]) -> Optional[str]:
        if not images:
            return None
        large_enough = [image for image in images if (image.get('width') or 0) >= COVER_SIZE]
        return min(large_enough, key=lambda image: image['width'], default=images[0])['url']

    def get_context_from_json(self, played: Dict[str, Any]) -> Tuple[str, str]:
        """The type and name of what a song was played from."""
        item = played.get('item') or played.get('track') or {}
        context = played.get('context')
        if item.get('type') == 'episode' and (not context or context['type'] == 'show'):
            return "show", (item.get('show') or {}).get('name') or ""
        if not context:
            album = item.get('album') or {}
            if not album.get('uri'):  # local files aren't in Spotify's catalog, so there's nothing to look up
                return "album", album.get('name') or ""
            context = {'type': "album", 'uri': album['uri']}
        if context['type'] == 'collection':
            return "collection", "Liked Songs"
        return context['type'], self._look_up_context_name(context['type'], context['uri'])

    def _look_up_context_name(self, context_type: str, uri: str) -> str:
        """The name of a playlist, album or artist, or "" if Spotify won't say."""
        if self._last_context[0] == uri:  # the same playlist, song after song
            return self._last_context[1]
        look_up = {'playlist': self.sp.playlist, 'album': self.sp.album, 'artist': self.sp.artist}.get(context_type)
        if not look_up or self.is_rate_limited():
            return ""
        spotify_logger.disabled = True
        try:
            name = look_up(uri)['name']
        except SpotifyException as e:
            self._note_rate_limit(e)
            if context_type != 'playlist' or not 400 <= (e.http_status or 0) < 500 or e.http_status == 429:
                return ""
            name = "DJ"  # the one playlist Spotify won't describe
        except NETWORK_ERRORS as e:
            logger.warning("Context fetch for %s timed out: %s", context_type, type(e).__name__)
            return ""
        finally:
            spotify_logger.disabled = False
        self._last_context = (uri, name)
        return name

    # ---- What was shown last, for when Spotify can't say -------------------------------------------
    def _remember(self, listening: Listening, unix_timestamp: int) -> Listening:
        stored = listening._asdict()
        stored['track_image_link'] = stored.pop('image_link')
        self.ctx_io.write_json_ctx({**stored, 'unix_timestamp': unix_timestamp, 'podcast': self.is_podcast}, self.right_side)
        logger.info("%s: %s, %s by %s playing from %s %s", self.name, listening.time_passed, listening.track_name,
                    listening.artist_name, listening.context_name, listening.context_type)
        return listening

    def _stored_listening(self) -> Listening:
        logger.info("Using stored context for %s", self.name)
        stored = self.ctx_io.read_json_ctx(self.right_side)
        if not stored:
            return UNAVAILABLE
        self.is_podcast = stored.get('podcast', False)
        return Listening(
            stored['track_name'], stored['artist_name'], describe_age(time.time() - stored['unix_timestamp'] / 1000),
            stored['context_type'], stored['context_name'], stored['track_image_link'], stored['album_name'])
