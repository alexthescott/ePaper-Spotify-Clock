"""Who may change the clock from a phone: whoever can read the code on its screen."""
import hmac
import secrets
import time
from typing import Callable, Dict, Optional

CODE_SECONDS = 5 * 60
SESSION_SECONDS = 30 * 60
WRONG_TRIES = 5
LOCKOUT_SECONDS = 60


class Access:
    """
    Gives out one code at a time, and swaps it for a session. A used code stops
    working, and so does one that was guessed wrong too often.
    """
    def __init__(self, on_change: Callable[[], None]):
        """on_change is called, maybe from another thread, when the screen should show a different code."""
        self.on_change = on_change
        self._code: Optional[str] = None
        self._code_ends = 0.0
        self._tries_left = 0
        self._locked_until = 0.0
        self._sessions: Dict[str, float] = {}

    def code(self) -> Optional[str]:
        """The code to show on the clock, if someone is waiting for one."""
        return self._code if time.monotonic() < self._code_ends else None

    def request(self, seconds: float = CODE_SECONDS) -> None:
        """Puts a code on the clock's screen, unless there's one already or guessing is locked out."""
        if self.code() or self.is_locked():
            return
        self._code = f"{secrets.randbelow(10 ** 6):06}"
        self._code_ends = time.monotonic() + seconds
        self._tries_left = WRONG_TRIES
        self.on_change()

    def is_locked(self) -> bool:
        return time.monotonic() < self._locked_until

    def unlock(self, attempt: str) -> Optional[str]:
        """Swaps the right code for a new session. The caller redraws the screen, once it knows what to show next."""
        code = self.code()
        if not code or self.is_locked():
            return None
        if not hmac.compare_digest(attempt.encode(), code.encode()):
            self._tries_left -= 1
            if not self._tries_left:
                self._code = None
                self._locked_until = time.monotonic() + LOCKOUT_SECONDS
                self.on_change()
            return None
        self._code = None
        session = secrets.token_urlsafe(24)
        self._sessions[session] = time.monotonic() + SESSION_SECONDS
        return session

    def is_open(self, session: str) -> bool:
        return time.monotonic() < self._sessions.get(session, 0.0)
