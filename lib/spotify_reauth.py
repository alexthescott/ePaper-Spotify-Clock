"""
Logs a Spotify account back in from a phone, once its refresh token expires
(see REFRESH_TOKEN_LIFETIME_DAYS in lib/spotify_user.py).

1. The clock shows a QR code for http://<clock's address>:8080/ (or the next free port)
2. LoginServer redirects the phone to Spotify's login page.
3. Spotify redirects to the HTTPS page in docs/, because it doesn't allow plain
   HTTP to a LAN address. That page forwards the phone to /callback here.
4. LoginServer trades the code for a token and saves it to cache/, where the
   running clock finds it (SpotifyUser.pick_up_reauth).

The clock runs this by itself. `make reauth` runs it by hand, for a first login
or to renew early.
"""
import argparse
import errno
import hmac
import ipaddress
import re
import secrets
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse


from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.spotify_user import SpotifyUser

PORT = 8080
PORTS_TO_TRY = 10  # other software may hold the first few, e.g. IPFS uses 8080
TIMEOUT_SECONDS = 10 * 60
LOCAL_NETWORKS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "127.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def is_local(host: str) -> bool:
    """Whether the relay page will forward to this address. Keep in step with isLocal() in docs/relay.js."""
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(address in network for network in LOCAL_NETWORKS)


def get_lan_ip() -> Optional[str]:
    """This machine's address on the local network, or None when it has none."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            # Connecting a UDP socket sends nothing; it only picks the outgoing interface.
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
        except OSError:
            return None
    return ip if is_local(ip) and not ip.startswith("127.") else None


class LoginServer:
    """
    Serves one user's login on the local network until stopped.

    Requests run on their own threads, so this keeps a separate SpotifyUser
    and never touches the one the clock is drawing from.
    """
    def __init__(self, name: str, main_user: bool = True, on_success: Callable[[], None] = lambda: None):
        self.main_user = main_user
        self.user = SpotifyUser(name=name, single_user=True, main_user=main_user, connect=False)
        self.on_success = on_success
        self.nonce = secrets.token_urlsafe(16)
        self.lock = threading.Lock()
        self.done = False
        self.httpd = self._bind()
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        logger.info("Waiting for %s to log in to Spotify on port %d", name, self.port)

    def _bind(self) -> ThreadingHTTPServer:
        for port in range(PORT, PORT + PORTS_TO_TRY):
            try:
                return ThreadingHTTPServer(("0.0.0.0", port), self._make_handler())
            except OSError as e:
                if e.errno != errno.EADDRINUSE:
                    raise
        raise OSError(errno.EADDRINUSE, f"Ports {PORT} to {PORT + PORTS_TO_TRY - 1} are all in use")

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def url(self) -> Optional[str]:
        """The address to put in the QR code, or None while off the network."""
        ip = get_lan_ip()
        return f"http://{ip}:{self.port}/" if ip else None

    def authorize_url(self, host_header: str) -> Optional[str]:
        """
        Spotify's login page, set to come back to whichever address the browser
        used to get here. That makes an SSH tunnel to 127.0.0.1 work too.
        """
        match = re.fullmatch(r"([\d.]+):(\d{1,5})", host_header)
        if not match or not is_local(match[1]):
            return None
        return self.user.reauth_manager().get_authorize_url(state=f"{host_header}~{self.nonce}")

    def finish(self, params: dict) -> tuple:
        """Handles Spotify's answer. Returns an HTTP status and a message for the phone."""
        nonce = params.get("state", [""])[0].rpartition("~")[2]
        if not hmac.compare_digest(nonce.encode(), self.nonce.encode()):
            return 403, "This login link is out of date. Scan the code on the clock again."
        with self.lock:
            if not self.done:
                if "error" in params:
                    logger.warning("Spotify login for %s was not approved", self.user.name)
                    return 400, "The login was cancelled. Scan the code on the clock to try again."
                if "code" not in params:
                    return 400, "Spotify didn't send a login code. Scan the code on the clock to try again."
                if not self.user.complete_reauth(params["code"][0]):
                    return 502, "Spotify didn't accept the login. Scan the code on the clock to try again."
                self.done = True
        return 200, "You're logged in. You can close this page."

    def _make_handler(self):
        login = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10  # phones open spare connections and leave them idle

            def log_message(self, *args):
                pass  # the default log would include login codes

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/":
                    target = login.authorize_url(self.headers.get("Host", ""))
                    if target:
                        self.send_response(302)
                        self.send_header("Location", target)
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    else:
                        self._respond(400, "Open this page using the clock's IP address.")
                elif parsed.path == "/callback":
                    status, message = login.finish(parse_qs(parsed.query))
                    self._respond(status, message)
                    if status == 200:
                        login.on_success()
                else:
                    self._respond(404, "Not found.")

            def _respond(self, status: int, message: str) -> None:
                body = (
                    "<!DOCTYPE html><html lang='en'><meta charset='utf-8'>"
                    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                    "<title>Spotify login</title>"
                    "<body style='font:1.25rem/1.5 system-ui,sans-serif;padding:2rem 1.5rem'>"
                    f"<p>{message}</p></body></html>"
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


def run_reauth(main_user: bool = True, name: str = "Spotify User") -> bool:
    """Serves a login from the terminal, and blocks until it completes or times out."""
    done = threading.Event()
    try:
        server = LoginServer(name, main_user, on_success=done.set)
    except OSError as e:
        print(f"Can't start the login server: {e}")
        return False

    url = server.url()
    print(f"\nLogging in '{name}'. Scan this with a phone on the same network:\n")
    if url:
        import qrcode  # rarely needed, and slow to load on a Pi Zero
        code = qrcode.QRCode()
        code.add_data(url)
        code.print_ascii(invert=True)
        print(f"  Or open {url}")
    print(f"  Over an SSH tunnel, open http://127.0.0.1:{server.port}/\n")
    print(f"Waiting up to {TIMEOUT_SECONDS // 60} minutes...")

    ok = done.wait(TIMEOUT_SECONDS)
    server.stop()
    print("Done." if ok else "Timed out. See cache/clock.log if a login failed.")
    return ok


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Log the clock in to Spotify from a phone.")
    parser.add_argument(
        '--secondary', action='store_true',
        help="Log in the second user (config's *_you keys) instead of the main one",
    )
    secondary = parser.parse_args().secondary
    user_name = display_settings.name_2 if secondary else display_settings.name_1
    sys.exit(0 if run_reauth(main_user=not secondary, name=user_name) else 1)
