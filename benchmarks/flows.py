"""
Times every critical flow of the clock, with a pretend network and display so
only our own code is measured. `make benchmark` runs it.

    python benchmarks/flows.py [--repo OTHER_CHECKOUT] [--json FILE] [--frames DIR]

--repo measures another checkout with this same script, to compare versions.
--frames saves what each flow drew and sent to the display, to prove that two
versions produce the same thing.
"""
import argparse
import importlib.util
import io
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
NIGHT = datetime(2026, 12, 31, 6, 47, tzinfo=timezone.utc)  # 10:47pm in San Diego
LOCATION = (32.7157, -117.1611)
SPI = bytearray()  # every byte "sent" to the display


# ---- A pretend display: the real driver, on pins that only take notes ------------------------------
def install_display() -> bool:
    """Puts Waveshare's own driver on a recording SPI bus. False if it isn't installed."""
    spec = importlib.util.find_spec("waveshare_epd")
    folder = os.environ.get("WAVESHARE_DIR") or (spec and spec.submodule_search_locations[0])
    if not folder:
        return False
    pins = types.ModuleType("waveshare_epd.epdconfig")
    pins.RST_PIN, pins.DC_PIN, pins.CS_PIN, pins.BUSY_PIN, pins.PWR_PIN = 17, 25, 8, 24, 18
    pins.digital_write = lambda pin, value: None
    pins.digital_read = lambda pin: 0
    pins.delay_ms = lambda ms: None
    pins.spi_writebyte = pins.spi_writebyte2 = SPI.extend
    pins.module_init = lambda cleanup=False: 0
    pins.module_exit = lambda cleanup=False: None
    package = types.ModuleType("waveshare_epd")
    package.__path__ = [folder]
    package.epdconfig = pins
    gpio = types.ModuleType("RPi")
    gpio.GPIO = types.ModuleType("RPi.GPIO")
    sys.modules.update({"waveshare_epd": package, "waveshare_epd.epdconfig": pins, "RPi": gpio, "RPi.GPIO": gpio.GPIO})
    return True


# ---- A pretend network ---------------------------------------------------------------------------
def cover(size: int, seed: int) -> bytes:
    """An album cover with smooth and busy parts, as a JPEG like Spotify's."""
    from PIL import Image
    small = Image.effect_mandelbrot((160, 160), (-2 + seed / 9, -1.4, 0.8, 1.4), 60)
    image = Image.merge("RGB", (small, small.transpose(Image.Transpose.ROTATE_90), small.transpose(Image.Transpose.FLIP_TOP_BOTTOM)))
    out = io.BytesIO()
    image.resize((size, size), Image.Resampling.BICUBIC).save(out, "JPEG", quality=88)
    return out.getvalue()


class Network:
    """Answers requests instantly with replies shaped like Spotify's and OpenWeather's."""
    def __init__(self):
        self.song = 1
        self.playing = True
        self.requests = []
        self.covers = {}

    def track(self) -> dict:
        images = [{"url": f"https://i.scdn.co/image/{size}/{self.song}", "width": size, "height": size} for size in (640, 300, 64)]
        return {"type": "track", "name": f"A Fairly Long Song Title, Part {self.song}", "uri": f"spotify:track:{self.song}", "duration_ms": 200000,
                "artists": [{"name": "The Example Artists"}, {"name": "A Guest"}],
                "album": {"name": f"Album {self.song}", "uri": f"spotify:album:{self.song}", "images": images}}

    def forecast(self) -> dict:
        now = datetime.now().replace(minute=0, second=0, microsecond=0)
        weather = [{"icon": "02n", "description": "few clouds"}]
        padding = [{"dt": i, "precipitation": 0} for i in range(60)]
        return {"lat": LOCATION[0], "lon": LOCATION[1], "minutely": padding,
                "hourly": [{"dt": int((now + timedelta(hours=i)).timestamp()), "feels_like": 60.4 + i % 9, "humidity": 50, "weather": weather} for i in range(48)],
                "daily": [{"dt": int((now.replace(hour=12) + timedelta(days=i)).timestamp()), "sunrise": int(now.replace(hour=6).timestamp()),
                           "temp": {"max": 66.2, "min": 54.1}, "weather": weather} for i in range(8)]}

    def answer(self, url: str):
        now = datetime.now()
        if "i.scdn.co" in url:
            _, size, song = url.rsplit("/", 2)
            return self.covers.setdefault((size, song), cover(int(size), int(song)))
        if "currently-playing" in url:
            return {"is_playing": True, "progress_ms": 1000, "timestamp": int(time.time() * 1000), "context": None, "item": self.track()} if self.playing else None
        if "recently-played" in url:
            played = datetime.now(timezone.utc) - timedelta(hours=3, minutes=5)
            return {"cursors": {"after": str(int(time.time() * 1000))},
                    "items": [{"track": self.track(), "context": None, "played_at": played.strftime("%Y-%m-%dT%H:%M:%S.000Z")}]}
        if "/albums/" in url:
            return {"name": f"Album {self.song}"}
        if "/geo/" in url:
            return {"lat": LOCATION[0], "lon": LOCATION[1]}
        if "/onecall" in url:
            return self.forecast()
        if "/forecast" in url:
            hours = [{"dt": int((now + timedelta(hours=3 * i)).timestamp()), "main": {"feels_like": 60 + i % 7, "temp_max": 66, "temp_min": 54},
                      "weather": [{"icon": "02n", "description": "few clouds"}]} for i in range(40)]
            return {"list": hours}
        if "/weather" in url:
            return {"main": {"feels_like": 63.4}, "sys": {"sunset": int(now.replace(hour=16, minute=50).timestamp()), "sunrise": int(now.replace(hour=6).timestamp())}}
        raise AssertionError(f"unexpected request: {url.split('?')[0]}")

    def install(self) -> None:
        import requests
        requests.Session.request = lambda session, method, url, **kwargs: self.reply(url)

    def reply(self, url: str):
        import requests
        self.requests.append(url.split("?")[0])
        body = self.answer(url)
        response = requests.Response()
        response.url, response.status_code = url, 204 if body is None else 200
        response._content = body if isinstance(body, bytes) else b"" if body is None else json.dumps(body).encode()
        return response


def make_workdir(repo: Path) -> Path:
    """The clock reads and writes relative to where it runs, so give it a throwaway folder."""
    folder = Path(tempfile.mkdtemp(prefix="epaper-benchmark-"))
    (folder / "config").mkdir()
    (folder / "cache/album_art").mkdir(parents=True)
    settings = json.loads((repo / "config/display_settings.json").read_text())
    settings["main_settings"].update(four_gray_scale=True, use_epd_libV2=True, sunset_flip=False, always_dark_mode=False)
    settings["weather_settings"].update(zip_code=92104, use_one_call_api=True, detailed_weather_forecast=True, minutes_idle_until_detailed_weather=60)
    settings["single_user_settings"].update(enable_single_user=True, album_art_right_side=True)
    (folder / "config/display_settings.json").write_text(json.dumps(settings))
    keys = ("spot_client_id_me", "spot_client_secret_me", "spot_client_id_you", "spot_client_secret_you", "ow_key")
    (folder / "config/keys.json").write_text(json.dumps({key: "benchmark" for key in keys}))
    (folder / "cache/.authcache1").write_text(json.dumps({
        "access_token": "a", "refresh_token": "r", "token_type": "Bearer", "expires_in": 3600, "expires_at": int(time.time()) + 3600,
        "scope": "user-read-private user-read-recently-played user-read-playback-state user-read-currently-playing"}))
    for name in ("Icons", "ePaperFonts"):
        (folder / name).symlink_to(repo / name)
    return folder


# ---- The flows -----------------------------------------------------------------------------------
class Flows:
    """Each flow is (setup, run). Setup isn't timed."""
    def __init__(self, repo: Path, frames: Path = None):
        self.repo, self.frames = repo, frames
        self.network = Network()
        self.network.install()
        self.has_display = install_display()
        from lib.clock import Clock
        self.clock = Clock()
        self.clock.local_run = False
        self.clock.build_image("5:20pm")

    def save(self, name: str) -> None:
        if self.frames:
            self.frames.mkdir(parents=True, exist_ok=True)
            self.clock.image_obj.get_image_obj().convert("L").save(self.frames / f"{name}.png")
            (self.frames / f"{name}.spi").write_bytes(bytes(SPI))

    def all(self) -> dict:
        flows = {
            "full refresh, same song": (self.blank, lambda: self.clock.build_image("5:20pm")),
            "full refresh, new song": (self.new_song, lambda: self.clock.build_image("5:20pm")),
            "full refresh, idle with forecast": (self.idle, lambda: self.clock.build_image("5:20pm")),
            "weather refresh": (self.expire_weather, self.refresh_weather),
            "song check": (self.resume, lambda: self.clock.spotify_user_1.check_song()),
            "night screen": (self.resume, self.draw_night),
            "login screen": (self.blank, lambda: self.clock.image_obj.draw_login_code("Me", "http://192.168.1.50:8080/", False, False)),
        }
        if self.has_display:
            flows["send full image to display"] = (self.blank_frame, self.clock.draw_to_epd)
            flows["minute tick"] = (self.before_tick, lambda: self.clock.push_time("5:21pm"))
        return flows

    def blank(self) -> None:
        SPI.clear()
        self.resume()
        self.clock.image_obj.clear_image()

    def resume(self) -> None:
        self.network.playing = True

    def new_song(self) -> None:
        self.network.song = self.network.song % 5 + 1
        self.network.answer(f"https://i.scdn.co/image/640/{self.network.song}")  # drawn now, so making the cover isn't timed
        self.network.answer(f"https://i.scdn.co/image/300/{self.network.song}")
        self.blank()

    def idle(self) -> None:
        self.blank()
        self.network.playing = False

    def blank_frame(self) -> None:
        self.blank()
        self.clock.build_image("5:20pm")

    def before_tick(self) -> None:
        self.blank_frame()
        SPI.clear()

    def expire_weather(self) -> None:
        for name in ("one_call_response.json", "local_weather_forecast.json"):
            Path("cache", name).unlink(missing_ok=True)
        for feed in ("now", "five_days", "one_call"):
            if hasattr(self.clock.weather, feed):  # older versions only kept files
                getattr(self.clock.weather, feed).fetched_at = 0

    def refresh_weather(self) -> None:
        self.clock.set_weather()
        self.clock.set_sunset_info()
        self.clock.weather.get_four_hour_forecast()

    def draw_night(self) -> None:
        from lib.overnight import Forecast, draw_overnight
        self.clock.image_obj.clear_image()
        draw_overnight(self.clock.image_obj, NIGHT, Forecast("Tomorrow", 66, 54, "02", "Few clouds", "6:50am"), LOCATION, "10:47pm")

    def measure(self, seconds: float) -> dict:
        results = {}
        for name, (setup, run) in self.all().items():
            times, stop = [], time.perf_counter() + seconds
            while len(times) < 5 or time.perf_counter() < stop and len(times) < 200:
                setup()
                self.network.requests.clear()
                started = time.perf_counter()
                run()
                times.append((time.perf_counter() - started) * 1000)
            results[name] = {"ms": statistics.median(times), "best": min(times), "runs": len(times), "requests": len(self.network.requests)}
            self.network.song = 5  # the new song is then always song 1
            setup()
            run()
            self.save(name.replace(" ", "-").replace(",", ""))
        return results


def measure_startup(repo: Path, runs: int = 5) -> dict:
    """From nothing to a Clock that's ready to draw, in a new process each time."""
    code = ("import sys, time; t = time.perf_counter(); sys.path[:0] = [%r, %r]; import flows;"
            "flows.Network().install(); flows.install_display();"
            "from lib.clock import Clock; Clock(); print('STARTUP', (time.perf_counter() - t) * 1000)") % (str(HERE), str(repo))
    times = []
    for _ in range(runs):
        out = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, check=True).stdout
        times.append(float(out.split("STARTUP ")[1]))
    return {"ms": statistics.median(times), "best": min(times), "runs": runs, "requests": None}


def main() -> None:
    parser = argparse.ArgumentParser(description="Times every critical flow of the clock")
    parser.add_argument("--repo", type=Path, default=HERE.parent)
    parser.add_argument("--seconds", type=float, default=2, help="how long to repeat each flow")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--frames", type=Path)
    args = parser.parse_args()
    repo = args.repo.resolve()
    outputs = {name: path.resolve() if path else None for name, path in (("json", args.json), ("frames", args.frames))}
    sys.argv = sys.argv[:1]  # lib.arg_parser would read ours
    sys.path.insert(0, str(repo))
    workdir = make_workdir(repo)
    os.chdir(workdir)
    try:
        results = {"startup": measure_startup(repo), **Flows(repo, outputs["frames"]).measure(args.seconds)}
    finally:
        os.chdir(HERE)
        shutil.rmtree(workdir)
    for name, result in results.items():
        print(f"{name:<34}{result['ms']:>9.1f} ms   best {result['best']:>8.1f}   {result['runs']} runs   requests {result['requests']}")
    if outputs["json"]:
        outputs["json"].write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
