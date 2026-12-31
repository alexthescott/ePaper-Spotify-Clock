"""
Draws the example screens on the project page (docs/), using the clock's own code.

    python tools/site_screens.py [path/to/keys.json]

To change the music, edit the songs below and run this again. It looks up each
track's details and cover with the Spotify app keys in config/keys.json; times
and weather are made up. The page only ever shows the finished images.
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import requests
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
KEYS = json.loads(Path(sys.argv[1] if len(sys.argv) > 1 else REPO / "config/keys.json").read_text())

from tests.conftest import SCOPE, WORKDIR  # noqa: E402  moves into a throwaway folder with dummy keys
from lib import spotify_reauth  # noqa: E402
from lib.clock import Clock  # noqa: E402
from lib.display_settings import display_settings  # noqa: E402

NAMES = ("Alex", "Emma")

# (Spotify track ID, playlist). The top of the page rotates through these.
ROTATING = [
    ("026pfPaB52WIGawu0PzN5j", "Tape Music"),
    ("1cWfBrjFUatCmVyWqsbtrQ", "Pandora is Dead"),
    ("3V3bFJqFOYvxbkA6yJRfmM", "Praying for The Metro"),
    ("5XGzLK66FsXQo8udTbsEYE", "Woods"),
    ("1gMn0jk3wTRbiSA8NFNyMa", "Tape Music"),
    ("1vDeycpTGuMFMFwyqOpfed", "Pandora is Dead"),
    ("4mUR5Tv0CvJtpmnUtzeIgd", "Anxious Buttermilk"),
    ("3Gc9pv0qFEZ7HSFPzfsxJe", "Woods"),
    ("1PtSw6zn89rXkZoMCcvgA4", "Praying for The Metro"),
]
# These always show, so keep their songs and playlists out of the list above.
TWO_PEOPLE = [("49lYeNtjK2w2gErCYz2ljk", "Fleece"), ("2wnsBaxrmkthIFAm6vqCuX", "June Bug")]
FORECAST = ("2tdNTV4xpZgiom27mENc2N", "Apathetic Cloudy Garbage")


def look_up(track_id: str, playlist: str, token: str) -> dict:
    response = requests.get(
        f"https://api.spotify.com/v1/tracks/{track_id}", headers={"Authorization": f"Bearer {token}"}, timeout=20)
    response.raise_for_status()
    track = response.json()
    cover = requests.get(track["album"]["images"][0]["url"], timeout=20)
    cover.raise_for_status()
    Path(f"{track_id}.jpg").write_bytes(cover.content)
    return {
        "id": track_id, "playlist": playlist, "title": track["name"], "album": track["album"]["name"],
        "artist": ", ".join(artist["name"] for artist in track["artists"]),
    }


def draw(path: str, time_str: str, songs: list, played: list, dark: bool = False, logged_out: bool = False) -> None:
    display_settings.name_1, display_settings.name_2 = NAMES
    display_settings.single_user = len(songs) < 2
    display_settings.always_dark_mode = dark
    clock = Clock()
    clock.weather = MagicMock()
    clock.weather.get_current_temperature_info.return_value = (64, 71, 55)
    clock.weather.get_four_hour_forecast.return_value = {
        "7PM": {"temp": 60, "desc_icon_id": "02n"}, "10PM": {"temp": 57, "desc_icon_id": "03n"},
        "1AM": {"temp": 55, "desc_icon_id": "10n"}, "4AM": {"temp": 54, "desc_icon_id": "09n"},
    }
    clock.misc.has_sun_set = lambda *args: False

    def use_saved_cover(track_id: str) -> bool:
        Image.open(f"{track_id}.jpg").save("cache/album_art/AlbumImage.PNG")
        clock.misc.resize_image("AlbumImage.PNG")
        clock.misc.resize_image("AlbumImage.PNG", (46, 46))
        return True
    clock.misc.get_album_art = use_saved_cover

    clock.spotify_user_1.needs_reauth = logged_out
    for user, song, since in zip((clock.spotify_user_1, clock.spotify_user_2), songs, played):
        info = (song["title"], song["artist"], since, "playlist", song["playlist"], song["id"], song["album"])
        user.get_spotipy_info = lambda info=info: info
    clock.build_image(time_str)
    if clock.login_server:
        clock.login_server.stop()
    # 3x, so browsers shrink it smoothly instead of dropping pixels
    image = clock.image_obj.get_image_obj().convert("L").resize((1200, 900), Image.Resampling.NEAREST)
    image.quantize(16).save(REPO / "docs/images" / path, optimize=True)


def main() -> None:
    response = requests.post(
        "https://accounts.spotify.com/api/token", data={"grant_type": "client_credentials"},
        auth=(KEYS["spot_client_id_me"], KEYS["spot_client_secret_me"]), timeout=20)
    response.raise_for_status()
    token = response.json()["access_token"]
    rotating, two_people, (forecast,) = [
        [look_up(track, playlist, token) for track, playlist in group] for group in (ROTATING, TWO_PEOPLE, [FORECAST])]

    os.makedirs("cache/album_art", exist_ok=True)
    for number in "12":
        Path(f"cache/.authcache{number}").write_text(json.dumps({
            "access_token": "a", "refresh_token": "r", "token_type": "Bearer",
            "expires_at": int(time.time()) + 3600, "scope": SCOPE}))
    spotify_reauth.PORT = 0
    spotify_reauth.LoginServer.url = lambda self: "http://192.168.1.50:8080/"

    shutil.rmtree(REPO / "docs/images/songs", ignore_errors=True)
    os.makedirs(REPO / "docs/images/songs")
    screens = []
    for number, song in enumerate(rotating, 1):
        draw(f"songs/{number}.png", "2:15pm", [song], ["is listening to"])
        screens.append({"src": f"images/songs/{number}.png", "alt": (
            f"The clock's screen. {NAMES[0]} is listening to {song['title']} by {song['artist']}, from the playlist "
            f"{song['playlist']}, next to the album art. Below are the temperature, the date and the time.")})
    draw("two-people.png", "2:15pm", two_people, ["is listening to", "3 hours ago"])
    draw("forecast.png", "6:40pm", [forecast], ["42 minutes ago"], dark=True)
    draw("login.png", "6:40pm", [], [], dark=True, logged_out=True)
    (REPO / "docs/songs.js").write_text(
        "// Written by tools/site_screens.py\nconst SONGS = " + json.dumps(screens, indent=2, ensure_ascii=False) + ";\n",
        encoding="utf-8")
    for song in rotating + two_people + [forecast]:
        print(f"{song['title']} | {song['artist']} | {song['album']} | {song['playlist']}")


if __name__ == "__main__":
    try:
        main()
    finally:
        os.chdir(REPO)
        shutil.rmtree(WORKDIR, ignore_errors=True)
