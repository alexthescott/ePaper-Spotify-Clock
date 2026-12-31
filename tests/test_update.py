"""`make update`, run for real against throwaway git repos with a pretend service."""
import json
import os
import shutil
import subprocess

import pytest

from tests.conftest import REPO
from tools.merge_settings import merge

FAKE = {
    "sudo": '[ "$1" != -v ] || [ -e "$FAKE_DIR/knows-password" ] || exit 1; [ "$1" != -n ] || [ ! -e "$FAKE_DIR/needs-password" ] || exit 1; echo "$*" >> "$FAKE_DIR/sudo.log"; [ "$1" != systemctl ] || cp lib/clock.py "$FAKE_DIR/running"',
    "journalctl": 'grep -q BROKEN "$FAKE_DIR/running" && echo "Traceback" || echo "Sleeping EPD"',
}
SETTINGS = "config/display_settings.json"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text, indent=4))


@pytest.fixture
def pi(tmp_path):
    """A clock that is one version behind GitHub, with its own settings."""
    github, clock, fake = tmp_path / "github", tmp_path / "clock", tmp_path / "fake"
    github.mkdir()
    git(github, "init", "-q", "-b", "main")
    write(github, {"lib/clock.py": "VERSION = 1\n", "requirements.txt": "a==1\n", ".gitignore": ".venv/\nconfig/keys.json\n",
                   SETTINGS: {"names": {"name_1": "Me"}, "main": {"dark": True, "partial": False}}})
    (github / "tools").mkdir()
    for name in ("update.sh", "merge_settings.py"):
        shutil.copy(REPO / "tools" / name, github / "tools")
    git(github, "add", "-A")
    git(github, "commit", "-qm", "old")
    git(tmp_path, "clone", "-q", str(github), str(clock))

    write(clock, {SETTINGS: {"names": {"name_1": "Emma"}, "main": {"dark": True, "partial": True}, "mine": 1},
                  "config/keys.json": "secret",
                  ".venv/bin/pip": '#!/bin/sh\necho "$*" >> "$FAKE_DIR/pip.log"\n',
                  ".venv/bin/python3": '#!/bin/sh\nexec python3 "$@"\n'})
    write(fake, {name: f"#!/bin/bash\n{body}\n" for name, body in FAKE.items()})
    for script in [*fake.iterdir(), *(clock / ".venv/bin").iterdir()]:
        script.chmod(0o755)

    def release(files):
        write(github, files)
        git(github, "add", "-A")
        git(github, "commit", "-qm", "new")

    def update():
        env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "FAKE_DIR": str(fake), "WAIT_SECONDS": "3"}
        return subprocess.run([str(clock / "tools/update.sh")], env=env, capture_output=True, text=True, timeout=30)
    clock_repo = type("Pi", (), {"path": clock, "fake": fake, "release": staticmethod(release), "update": staticmethod(update)})
    clock_repo.version = staticmethod(lambda: git(clock, "log", "-1", "--format=%s"))
    clock_repo.settings = staticmethod(lambda: json.loads((clock / SETTINGS).read_text()))
    return clock_repo


def test_updates_and_keeps_this_clocks_settings(pi):
    pi.release({"lib/clock.py": "VERSION = 2\n", SETTINGS: {"names": {"name_1": "Me"}, "main": {"dark": False, "new": 5}}})
    result = pi.update()
    assert result.returncode == 0, result.stderr
    assert pi.version() == "new"
    assert pi.settings() == {"names": {"name_1": "Emma"}, "main": {"dark": False, "new": 5}, "mine": 1}
    assert (pi.path / "config/keys.json").read_text() == "secret"
    assert not (pi.fake / "pip.log").exists()  # packages didn't change


@pytest.mark.parametrize("bad", ["BROKEN = True\n", "this is not python\n"])
def test_goes_back_if_the_new_version_does_not_draw_or_start(pi, bad):
    before = pi.settings()
    pi.release({"lib/clock.py": bad, "requirements.txt": "a==2\n"})
    result = pi.update()
    assert result.returncode == 1 and "old version is running again" in result.stderr
    assert pi.version() == "old" and pi.settings() == before
    assert "BROKEN" not in (pi.fake / "running").read_text()
    assert len((pi.fake / "pip.log").read_text().splitlines()) == 2  # new packages, then the old ones again


def test_leaves_local_code_changes_alone(pi):
    pi.release({"lib/clock.py": "VERSION = 2\n"})
    (pi.path / "lib/clock.py").write_text("MY_EDIT = 1\n")
    assert pi.update().returncode == 1
    assert (pi.path / "lib/clock.py").read_text() == "MY_EDIT = 1\n" and pi.version() == "old"


def test_does_nothing_when_up_to_date(pi):
    result = pi.update()
    assert result.returncode == 0 and "Already up to date" in result.stdout
    assert not (pi.fake / "sudo.log").exists()


@pytest.mark.parametrize("files, updated", [
    ([], True),  # sudo never asks on this Pi, though `sudo -v` still would
    (["needs-password", "knows-password"], True),
    (["needs-password"], False),
])
def test_asks_for_a_password_only_if_the_pi_needs_one(pi, files, updated):
    for name in files:
        (pi.fake / name).touch()
    pi.release({"lib/clock.py": "VERSION = 2\n"})
    result = pi.update()
    assert (result.returncode == 0) is updated and pi.version() == ("new" if updated else "old")
    assert updated or "needs your password" in result.stderr


def test_removed_settings_stay_removed():
    assert merge({"a": 1, "b": 1}, {"a": 2, "b": 2, "c": 3}, {"a": 1}) == {"a": 2, "c": 3}
