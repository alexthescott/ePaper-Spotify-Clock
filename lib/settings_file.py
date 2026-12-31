"""
The clock's settings and keys as a phone sees them: flat forms, where every
value is text. What the settings mean is in lib/display_settings.py.
"""
import json
import os
from typing import Any, Dict, List

from lib.schedule import NIGHT_END_HOUR, NIGHT_START_HOUR

SETTINGS_PATH = "config/display_settings.json"
KEYS_PATH = "config/keys.json"

Form = Dict[str, str]

SPOTIFY_FIELDS = {whose: (f"spot_client_id_{whose}", f"spot_client_secret_{whose}") for whose in ("me", "you")}
WEATHER_FIELD = "ow_key"
KEY_FIELDS = (*SPOTIFY_FIELDS["me"], *SPOTIFY_FIELDS["you"], WEATHER_FIELD)

LONGEST_NAME = 14  # leaves room beside it for "is listening to"

# The night runs past midnight, and login codes stay up until 2am of it
START_HOURS, END_HOURS = range(18, 24), range(4, 12)

CHOICES = {
    "people": ("one", "two"),
    "unit": ("f", "c"),
    "hours": ("12", "24"),
    "dark": ("never", "sunset", "always"),
    "side": ("left", "right"),
    "night_start": tuple(map(str, START_HOURS)),
    "night_end": tuple(map(str, END_HOURS)),
}


def _read(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write(path: str, contents: Dict[str, Any], mode: int) -> None:
    """Replaces the file in one step, so losing power can't leave half of one."""
    temporary = path + ".tmp"
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as f:
        json.dump(contents, f, indent=4, ensure_ascii=False)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


# ---- Settings --------------------------------------------------------------------------------------
def read_settings() -> Form:
    settings = _read(SETTINGS_PATH)
    main, night = settings["main_settings"], settings.get("night_settings", {})
    single, weather = settings["single_user_settings"], settings["weather_settings"]
    return {
        "people": "one" if single["enable_single_user"] else "two",
        "name_1": settings["clock_names"]["name_1"],
        "name_2": settings["clock_names"]["name_2"],
        "zip_code": str(weather["zip_code"] or ""),
        "unit": "c" if weather["metric_units"] else "f",
        "hours": "24" if main["twenty_four_hour_clock"] else "12",
        "dark": "always" if main["always_dark_mode"] else "sunset" if main["sunset_flip"] else "never",
        "side": "right" if single["album_art_right_side"] else "left",
        "night_start": str(night.get("start_hour", NIGHT_START_HOUR)),
        "night_end": str(night.get("end_hour", NIGHT_END_HOUR)),
    }


def find_mistakes(form: Form) -> Dict[str, str]:
    """What's wrong with a filled in form, by field."""
    mistakes = {field: "Pick one of these." for field, choices in CHOICES.items() if form[field] not in choices}
    for field in ("name_1", "name_2") if form["people"] == "two" else ("name_1",):
        if not form[field] or not form[field].isprintable():
            mistakes[field] = "Type a name."
        elif len(form[field]) > LONGEST_NAME:
            mistakes[field] = f"That's too long for the clock. Use up to {LONGEST_NAME} letters."
    zip_code = form["zip_code"]
    if zip_code and not (len(zip_code) == 5 and zip_code.isascii() and zip_code.isdigit()):
        mistakes["zip_code"] = "A zip code has 5 digits."
    return mistakes


def write_settings(form: Form) -> None:
    """Saves a form without mistakes, leaving settings that aren't on it alone."""
    settings = _read(SETTINGS_PATH)
    settings["clock_names"].update(name_1=form["name_1"], name_2=form["name_2"])
    settings["weather_settings"].update(zip_code=form["zip_code"], metric_units=form["unit"] == "c")
    settings["main_settings"].update(
        twenty_four_hour_clock=form["hours"] == "24",
        always_dark_mode=form["dark"] == "always", sunset_flip=form["dark"] == "sunset")
    settings["single_user_settings"].update(
        enable_single_user=form["people"] == "one", album_art_right_side=form["side"] == "right")
    settings.setdefault("night_settings", {}).update(
        start_hour=int(form["night_start"]), end_hour=int(form["night_end"]))
    _write(SETTINGS_PATH, settings, 0o644)


# ---- Keys ------------------------------------------------------------------------------------------
def read_keys() -> Form:
    try:
        saved = _read(KEYS_PATH)
    except (OSError, json.JSONDecodeError):
        saved = {}
    return {field: str(saved.get(field) or "") for field in KEY_FIELDS}


def needed_keys(people: str) -> List[str]:
    return [*SPOTIFY_FIELDS["me"], *(SPOTIFY_FIELDS["you"] if people == "two" else ()), WEATHER_FIELD]


def write_keys(keys: Form) -> None:
    """Saves these keys, leaving anything else in the file alone."""
    try:
        saved = _read(KEYS_PATH)
    except (OSError, json.JSONDecodeError):
        saved = {}
    _write(KEYS_PATH, {**saved, **keys}, 0o600)


def is_set_up() -> bool:
    keys = read_keys()
    return all(keys[field] for field in needed_keys(read_settings()["people"]))
