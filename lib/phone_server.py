"""The web server for lib/phone_site.py. It only answers on the local network."""
import re
import secrets
import threading
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import parse_qsl, urlsplit

from lib import spotify_reauth
from lib.clock_logging import logger
from lib.phone_pages import NONCE, message_page
from lib.phone_site import PhoneSite, Reply

FONT = Path(__file__).resolve().parent.parent / "docs/fonts/clock.woff"
MOST_BYTES = 16 * 1024  # of a filled in form
SESSION_COOKIE = "clock"


class PhoneServer:
    """Serves a PhoneSite until stopped."""
    def __init__(self, site: PhoneSite):
        self.site = site
        self.lock = threading.Lock()  # one request at a time changes things
        self.httpd: Optional[ThreadingHTTPServer] = None

    def start(self) -> bool:
        """Returns False if there's no free port. The clock works without this server."""
        try:
            self.httpd = spotify_reauth.listen(type("Handler", (PhoneHandler,), {"server_phone": self}))
        except OSError as e:
            logger.error("Could not start the settings page: %s", e)
            return False
        self.site.port = self.httpd.server_address[1]
        logger.info("The settings page is on port %d", self.site.port)
        return True

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def url(self) -> Optional[str]:
        """The page's address, or None while it can't be reached."""
        ip = spotify_reauth.get_lan_ip()
        return f"http://{ip}:{self.site.port}/" if ip and self.httpd else None


class PhoneHandler(BaseHTTPRequestHandler):
    server_phone: PhoneServer
    timeout = 10  # phones open spare connections and leave them idle

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        host = self.headers.get("Host", "")
        if url.path == "/clock.woff":
            self._send(200, FONT.read_bytes(), "font/woff", {"Cache-Control": "max-age=86400"})
        elif re.fullmatch(r"[\w-]+\.local(:\d+)?", host) and self.server_phone.url():
            # Easy to remember, but Spotify logins need the address in numbers
            self._reply(Reply(302, location=self.server_phone.url().rstrip("/") + "/" + url.path.lstrip("/")))
        elif not spotify_reauth.local_ip(host):
            self._reply(Reply(400, message_page("Open this page using the clock's IP address.")))
        else:
            self._answer(lambda: self.server_phone.site.get(url.path, dict(parse_qsl(url.query)), self._session()))

    def do_POST(self) -> None:
        host = self.headers.get("Host", "")
        # Another website's page could send a form here, so check where it's from
        if not spotify_reauth.local_ip(host) or self.headers.get("Origin", f"http://{host}") != f"http://{host}":
            self.close_connection = True
            self._reply(Reply(403, message_page("Open this page using the clock's IP address.")))
            return
        form = self._read_form()
        if form is None:
            self.close_connection = True
            self._reply(Reply(413, message_page("That's too much to fit in the form.")))
            return
        self._answer(lambda: self.server_phone.site.post(urlsplit(self.path).path, form, self._session()))

    def _read_form(self) -> Optional[Dict[str, str]]:
        length = self.headers.get("Content-Length", "0")
        if not length.isdecimal() or int(length) > MOST_BYTES:
            return None
        body = self.rfile.read(int(length)).decode("utf-8", errors="replace")
        return dict(parse_qsl(body, keep_blank_values=True))

    def _session(self) -> str:
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(SESSION_COOKIE)
        except CookieError:
            return ""
        return cookie.value if cookie else ""

    def _answer(self, ask) -> None:
        try:
            with self.server_phone.lock:
                reply = ask()
        except Exception as e:
            logger.exception("The settings page failed: %s", type(e).__name__)
            reply = Reply(500, message_page("Something went wrong on the clock. Its log has the details."))
        self._reply(reply)
        if reply.is_last:
            self.server_phone.site.finish()

    def _reply(self, reply: Reply) -> None:
        nonce = secrets.token_urlsafe(16)
        headers = {
            "Cache-Control": "no-store",
            "Referrer-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": (
                f"default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; img-src data:; connect-src 'self'; "
                f"script-src 'nonce-{nonce}'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),
        }
        if reply.location:
            headers["Location"] = reply.location
        if reply.session:
            # Lax rather than Strict, so that it's still there after coming back from Spotify
            headers["Set-Cookie"] = f"{SESSION_COOKIE}={reply.session}; Path=/; HttpOnly; SameSite=Lax"
        self._send(reply.status, reply.page.replace(NONCE, nonce).encode("utf-8"), "text/html; charset=utf-8", headers)

    def _send(self, status: int, body: bytes, content_type: str, headers: Dict[str, str]) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
