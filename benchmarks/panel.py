"""
Times the real display, split into what the panel itself takes and what our
code takes. Run it on the Pi with the clock stopped:

    sudo systemctl stop epaper-clock
    .venv/bin/python benchmarks/panel.py [--repo OTHER_CHECKOUT]
    sudo systemctl start epaper-clock
"""
import argparse
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Stopwatch:
    """Adds up time spent in some of the driver's functions while they're wrapped."""
    def __init__(self):
        self.seconds = {}

    def wrap(self, owner, name: str, label: str) -> None:
        original = getattr(owner, name)

        def timed(*args, **kwargs):
            started = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                self.seconds[label] = self.seconds.get(label, 0) + time.perf_counter() - started
        setattr(owner, name, timed)


def main() -> None:
    parser = argparse.ArgumentParser(description="Times the real display")
    parser.add_argument("--repo", type=Path, default=HERE.parent)
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args()
    repo = args.repo.resolve()
    sys.argv = sys.argv[:1]
    sys.path[:0] = [str(HERE), str(repo)]
    import flows
    workdir = flows.make_workdir(repo)
    os.chdir(workdir)
    try:
        flows.Network().install()
        from lib.clock import Clock
        from waveshare_epd import epdconfig
        clock = Clock()
        assert not clock.local_run, "no display driver here"
        watch = Stopwatch()
        watch.wrap(clock.epd, "ReadBusy", "panel working")
        watch.wrap(epdconfig, "delay_ms", "fixed delays")
        watch.wrap(epdconfig, "spi_writebyte", "sending")
        watch.wrap(epdconfig, "spi_writebyte2", "sending")
        clock.build_image("5:20pm")
        steps = (("wake", clock.init_epd), ("full image", clock.draw_to_epd), ("sleep", clock.epd.sleep),
                 ("minute tick", lambda: clock.push_time("5:21pm")), ("minute tick back", lambda: clock.push_time("5:20pm")))
        for _ in range(args.rounds):
            for name, step in steps:
                watch.seconds.clear()
                started = time.perf_counter()
                step()
                total = time.perf_counter() - started
                parts = dict(watch.seconds)
                if "panel working" in parts:  # waiting for the panel is done in short delays
                    parts["fixed delays"] = max(0, parts.get("fixed delays", 0) - parts["panel working"])
                parts["our code"] = total - sum(parts.values())
                print(f"{name:<18}{total:>7.3f} s   " + "   ".join(f"{label} {seconds:.3f}" for label, seconds in parts.items()))
    finally:
        os.chdir(HERE)
        shutil.rmtree(workdir)


if __name__ == "__main__":
    main()
