REPO_DIR := $(shell pwd)
VENV := $(REPO_DIR)/.venv
PYTHON := $(VENV)/bin/python3
PIP := $(VENV)/bin/pip
WAVESHARE_DIR := $(HOME)/e-Paper

UNAME_S := $(shell uname -s)
UNAME_M := $(shell uname -m)
ON_PI := $(shell [ "$(UNAME_S)" = "Linux" ] && echo yes || echo no)

# make setup V=1  -> trace every command (set -x) and pass -v to pip.
ifdef V
SHELL := /bin/bash -x
PIP_V := -v
else
PIP_V :=
endif

.PHONY: setup venv deps system-deps waveshare configs systemd local-test test benchmark reauth update clean list

# Lists all targets (derived from .PHONY, so keep that list current).
list:
	@grep -E '^\.PHONY:' Makefile | head -1 | cut -d: -f2 | tr ' ' '\n' | grep -v '^$$'

# Full first-time setup. Safe to re-run.
setup: venv system-deps deps waveshare configs systemd
	@echo "Setup complete. Edit config/keys.json, then start the service and scan the QR code on the clock to log in to Spotify."

venv:
	@test -d $(VENV) || python3 -m venv --system-site-packages $(VENV)

deps: venv
	$(PIP) install $(PIP_V) --upgrade pip
	$(PIP) install $(PIP_V) -r requirements.txt

# System packages needed by Pillow/imagemagick dithering/the waveshare lib.
# RPi.GPIO/spidev/gpiozero/lgpio are intentionally installed via apt, not pip:
# Raspberry Pi OS ships prebuilt, proven bindings for these (python3-lgpio in
# particular is the modern chardev GPIO backend — pip's sdist needs swig to
# build from source and even then doesn't match the apt-provided one). The
# venv is created with --system-site-packages (see the venv target) so it
# can see these instead of needing its own copies.
system-deps: venv
ifeq ($(ON_PI),yes)
	sudo apt-get update
	sudo apt-get install -y git python3-pip python3-pil python3-numpy python3-venv \
		libjpeg-dev zlib1g-dev libopenjp2-7-dev libtiff-dev python3-dev \
		python3-lgpio python3-rpi.gpio python3-spidev python3-gpiozero
	@if [ "$$(sudo raspi-config nonint get_spi)" != "0" ]; then \
		sudo raspi-config nonint do_spi 0; \
		echo "SPI enabled — reboot required before the EPD will respond."; \
	fi
	sudo usermod -aG gpio,spi $(shell whoami)
	@echo "Added $(shell whoami) to gpio/spi groups — log out and back in (or reboot) for this to take effect."
else
	@echo "Skipping system-deps: not running on Linux (ON_PI=$(ON_PI)). Run this target on the Pi."
endif

# Clones and installs Waveshare's e-Paper driver library, which is not
# published on PyPI and must come straight from their repo.
waveshare:
ifeq ($(ON_PI),yes)
	@if [ ! -d $(WAVESHARE_DIR) ]; then \
		git clone --depth 1 https://github.com/waveshare/e-Paper.git $(WAVESHARE_DIR); \
	else \
		echo "$(WAVESHARE_DIR) already exists, skipping clone"; \
	fi
	cd $(WAVESHARE_DIR)/RaspberryPi_JetsonNano/python && $(PIP) install $(PIP_V) .
	# waveshare-epd's setup.py picks its GPIO dep by checking for
	# /sys/bus/platform/drivers/gpiomem-bcm2835; on some Pi kernels that
	# path doesn't exist, so it wrongly installs Jetson.GPIO, which ships
	# its own RPi.GPIO-namespace shim that shadows the real, working
	# apt-provided RPi.GPIO (venv-local packages always win over
	# --system-site-packages). Strip it so the real RPi.GPIO resolves.
	@$(PIP) show Jetson.GPIO >/dev/null 2>&1 && $(PIP) uninstall -y Jetson.GPIO || true
	@$(PYTHON) -c "from waveshare_epd import epd4in2_V2" || \
		(echo "ERROR: waveshare_epd installed but not importable from $(VENV) — check the install output above." && exit 1)
else
	@echo "Skipping waveshare: not running on Linux (ON_PI=$(ON_PI)). Run this target on the Pi."
endif

# Copies config templates into place without ever overwriting real,
# user-populated config files.
configs:
	@[ -f config/keys.json ] || cp config/keys.json.example config/keys.json
	@echo "Config templates in place. Edit config/keys.json with your Spotify + OpenWeatherMap credentials."

# Generates and installs the systemd unit, then enables (but does not
# start) it — first run needs a Spotify login, see 'setup'.
systemd:
ifeq ($(ON_PI),yes)
	sed -e 's|__USER__|$(shell whoami)|' -e 's|__REPO_DIR__|$(REPO_DIR)|' \
		systemd/epaper-clock.service.template | sudo tee /etc/systemd/system/epaper-clock.service > /dev/null
	sudo systemctl daemon-reload
	sudo systemctl enable epaper-clock.service
	@echo "epaper-clock.service installed and enabled. Log in with 'make reauth', then: sudo systemctl start epaper-clock"
else
	@echo "Skipping systemd: not running on Linux (ON_PI=$(ON_PI)). Run this target on the Pi."
endif

# Renders one frame locally (no EPD hardware required) for dev/testing.
local-test: deps
	$(PYTHON) main.py --local

# Runs the test suite. Needs no display, network or real credentials.
test: venv
	$(PIP) install $(PIP_V) -r requirements-dev.txt
	$(PYTHON) -m pytest tests

# Times every critical flow on this machine, without the network or the display.
benchmark:
	$(PYTHON) benchmarks/flows.py

# Logs in to Spotify from a phone: prints a QR code to scan. For the first login,
# or to renew before the 180-day expiry; after that the clock shows its own code.
# Pass ARGS=--secondary for the second user.
reauth: deps
	$(PYTHON) -m lib.spotify_reauth $(ARGS)

# Installs the newest version from GitHub, keeping this clock's settings, and
# goes back to the old version if the new one doesn't draw to the display.
update:
ifeq ($(ON_PI),yes)
	@tools/update.sh
else
	@echo "Skipping update: not running on Linux (ON_PI=$(ON_PI)). Run this target on the Pi."
endif

clean:
	rm -rf $(VENV)
