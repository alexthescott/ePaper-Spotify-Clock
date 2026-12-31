#!/bin/bash
# Updates this clock to the newest version on GitHub: `make update`.
# Keeps its settings, restarts it, and goes back to the old version if the new
# one doesn't draw. Everything is inside main() because bash reads a script as
# it runs, and this file may be replaced halfway through.
set -uo pipefail

SERVICE=epaper-clock
SETTINGS=config/display_settings.json
WAIT_SECONDS=${WAIT_SECONDS:-120}

say() { echo "==> $*"; }
die() { echo "Not updated: $*" >&2; exit 1; }

install_packages() { .venv/bin/pip install -q -r requirements.txt; }

# Drew to the display, or is in its 2am-6am pause, without failing since $1.
clock_works() {
  local since=$1 deadline=$((SECONDS + WAIT_SECONDS)) log
  while [ $SECONDS -lt $deadline ]; do
    log=$(journalctl -u $SERVICE --since "@$since" --no-pager -o cat 2>/dev/null)
    grep -qE "Failure occurred|Traceback|CRITICAL|Failed with result" <<<"$log" && return 1
    grep -qE "Sleeping EPD|still sleeping" <<<"$log" && return 0
    sleep 2
  done
  return 1
}

restart_and_check() {
  local since
  since=$(date +%s)
  sudo systemctl restart $SERVICE && clock_works "$since"
}

main() {
  cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
  local old new saved packages_changed=no

  [ "$(git branch --show-current)" = main ] || die "this folder isn't on the main branch"
  if git status --porcelain --untracked-files=no | grep -v " $SETTINGS\$"; then
    die "the files above have local changes. Commit or undo them first"
  fi
  git fetch -q origin main || die "couldn't reach GitHub"
  old=$(git rev-parse HEAD); new=$(git rev-parse origin/main)
  if [ "$old" = "$new" ]; then say "Already up to date ($(git log -1 --format='%h %s'))"; exit 0; fi
  git merge-base --is-ancestor "$old" "$new" || die "this clock has commits that aren't on GitHub"

  say "New in this update:"
  git log --format='    %h %s' "$old..$new"
  sudo -v || die "restarting the clock needs your password"

  saved=$(mktemp -d) || exit 1
  cp -p $SETTINGS "$saved/mine.json" || die "couldn't back up $SETTINGS"
  git show "$old:$SETTINGS" > "$saved/old.json"
  git show "$new:$SETTINGS" > "$saved/new.json"
  git show "$new:tools/merge_settings.py" > "$saved/merge_settings.py"
  python3 "$saved/merge_settings.py" "$saved/old.json" "$saved/mine.json" "$saved/new.json" > "$saved/merged.json" \
    || die "couldn't carry over $SETTINGS (is it valid JSON?)"
  git diff --quiet "$old" "$new" -- requirements.txt || packages_changed=yes

  # Only $SETTINGS can differ from git here, and it is saved above.
  roll_back() {
    say "$1. Going back to $(git log -1 --format='%h' "$old")"
    git reset -q --hard "$old" && cp -p "$saved/mine.json" $SETTINGS
    [ $packages_changed = no ] || install_packages
    if restart_and_check; then
      echo "The old version is running again. See: journalctl -u $SERVICE" >&2
    else
      echo "The old version isn't drawing either, so check the display and network. See: journalctl -u $SERVICE" >&2
    fi
    rm -rf "$saved"
    exit 1
  }
  trap 'roll_back "Interrupted"' INT TERM

  git reset -q --hard "$new" || roll_back "Couldn't switch versions"
  cat "$saved/merged.json" > $SETTINGS
  if [ $packages_changed = yes ]; then
    say "Installing packages (this can take a few minutes on a Pi Zero)"
    install_packages || roll_back "Packages didn't install"
  fi
  .venv/bin/python3 -B -c "import lib.clock" || roll_back "The new version doesn't start"

  say "Restarting, then waiting for it to draw"
  restart_and_check || roll_back "The new version didn't draw within $WAIT_SECONDS seconds"
  trap - INT TERM
  rm -rf "$saved"
  say "Updated to $(git log -1 --format='%h %s')"
  if ! git diff --quiet "$old" "$new" -- systemd; then say "The service file changed too. Run: make systemd"; fi
  exit 0
}

main "$@"
