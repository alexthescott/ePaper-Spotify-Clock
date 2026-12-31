"""
Logs a Spotify account back in from a phone, once its refresh token expires
(see REFRESH_TOKEN_LIFETIME_DAYS in lib/spotify_login.py).

1. The clock shows a QR code for http://<clock's address>:8080/ (or the next free port)
2. LoginServer redirects the phone to Spotify's login page.
3. Spotify redirects to the HTTPS page in docs/, because it doesn't allow plain
   HTTP to a LAN address. That page forwards the phone to /callback here.
4. LoginServer trades the code for a token and saves it to cache/, where the
   running clock finds it (SpotifyLogin.pick_up_new_login).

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
from typing import Callable, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from lib.clock_logging import logger
from lib.display_settings import display_settings
from lib.spotify_login import SpotifyLogin

PORT = 8080
PORTS_TO_TRY = 10  # other software may hold the first few, e.g. IPFS uses 8080
TIMEOUT_SECONDS = 10 * 60
LOCAL_NETWORKS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "127.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]

PAGE = (
    "<!DOCTYPE html><html lang='en'><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
    "<title>Spotify login</title>"
    "<body style='font:1.25rem/1.5 system-ui,sans-serif;padding:2rem 1.5rem'>"
    "<p>{message}</p></body></html>")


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


def local_ip(host_header: str) -> Optional[str]:
    """The IP address a browser used to get here, or None if it used a name or isn't on the local network."""
    match = re.fullmatch(r"([\d.]+)(:\d{1,5})?", host_header)
    return match[1] if match and is_local(match[1]) else None


def listen(handler: type) -> ThreadingHTTPServer:
    """Starts a web server in the background, on the first free port."""
    for port in range(PORT, PORT + PORTS_TO_TRY):
        try:
            httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            continue
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd
    raise OSError(errno.EADDRINUSE, f"Ports {PORT} to {PORT + PORTS_TO_TRY - 1} are all in use")


class LoginServer:
    """
    Serves one user's login on the local network until stopped.

    Requests run on their own threads, so this keeps a separate SpotifyLogin
    and never touches the one the clock is using.
    """
    def __init__(self, name: str, main_user: bool, on_success: Callable[[], None] = lambda: None, return_to: str = ""):
        """return_to is a ":port/path" on this machine to send the phone to afterwards."""
        self.main_user = main_user
        self.login = SpotifyLogin(name, main_user)
        self.on_success = on_success
        self.return_to = return_to
        self.nonce = secrets.token_urlsafe(16)
        self.lock = threading.Lock()
        self.done = False
        self.httpd = listen(type("Handler", (LoginHandler,), {"server_login": self}))
        self.port = self.httpd.server_address[1]
        logger.info("Waiting for %s to log in to Spotify on port %d", name, self.port)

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
        if ":" not in host_header or not local_ip(host_header):
            return None
        return self.login.reauth_manager().get_authorize_url(state=f"{host_header}~{self.nonce}")

    def finish(self, params: dict) -> Tuple[int, str]:
        """Handles Spotify's answer. Returns an HTTP status and a message for the phone."""
        nonce = params.get("state", [""])[0].rpartition("~")[2]
        if not hmac.compare_digest(nonce.encode(), self.nonce.encode()):
            return 403, "This login link is out of date. Scan the code on the clock again."
        with self.lock:
            if not self.done:
                if "error" in params:
                    logger.warning("Spotify login for %s was not approved", self.login.name)
                    return 400, "The login was cancelled. Scan the code on the clock to try again."
                if "code" not in params:
                    return 400, "Spotify didn't send a login code. Scan the code on the clock to try again."
                if not self.login.finish(params["code"][0]):
                    return 502, "Spotify didn't accept the login. Scan the code on the clock to try again."
                self.done = True
        return 200, "You're logged in. You can close this page."


class LoginHandler(BaseHTTPRequestHandler):
    """Answers the phone. LoginServer makes a subclass that knows which login it's for."""
    server_login: LoginServer
    timeout = 10  # phones open spare connections and leave them idle

    def log_message(self, *args) -> None:
        pass  # the default log would include login codes

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path == "/":
            self._start_login()
        elif url.path == "/callback":
            self._finish_login(parse_qs(url.query))
        else:
            self._respond(404, "Not found.")

    def _start_login(self) -> None:
        target = self.server_login.authorize_url(self.headers.get("Host", ""))
        if target:
            self._redirect(target)
        else:
            self._respond(400, "Open this page using the clock's IP address.")

    def _redirect(self, target: str) -> None:
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _finish_login(self, params: dict) -> None:
        status, message = self.server_login.finish(params)
        ip = local_ip(self.headers.get("Host", ""))
        if status == 200 and self.server_login.return_to and ip:
            self._redirect(f"http://{ip}{self.server_login.return_to}")
        else:
            self._respond(status, message)
        if status == 200:
            self.server_login.on_success()

    def _respond(self, status: int, message: str) -> None:
        body = PAGE.format(message=message).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def print_qr_code(url: str) -> None:
    import qrcode  # rarely needed, and slow to load on a Pi Zero
    code = qrcode.QRCode()
    code.add_data(url)
    code.print_ascii(invert=True)


def run_reauth(main_user: bool, name: str) -> bool:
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
        print_qr_code(url)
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
