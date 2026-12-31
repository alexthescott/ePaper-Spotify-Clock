# ePaper Clock: Spotify and Weather
### TLDR: Desktop clock designed primarily to help read/see Spotify listening info

<p align="center">
	<img src="spotify_epaper_preview.png" width="400">
	<img src="spotify_epaper_preview2.png" width="400">
</p>

### 🕰️ Quick Project Overview
Python + Bash with a Raspberry Pi and [Waveshare's 4.2in ePaper display](https://www.waveshare.com/product/4.2inch-e-paper-module.htm) and ePaper library, using [Spotipy](https://spotipy.readthedocs.io/en/2.22.1/) for track info, [OpenWeathermap](https://openweathermap.org/) for weather info, and [Pillow](https://pillow.readthedocs.io/en/stable/) to generate/display image.

### 💽 Technical Overview
- main.py only engages with ePaper functionality after determining the availability of Waveshare's epd library.
```bash

python3 main.py --clock		# push image to ePaper or save local .png every ~3 minutes most of the day 
python3 main.py --local		# generate local test_output/clock_output.png 
python3 main.py -v 		# enable STDOUT logging
```
- launch_epaper.sh is a single-shot runner for main.py, intended to be invoked by systemd (see Install Guide below) which handles restarts/backoff.
```bash

./launch_epaper.sh --clock	# push image to ePaper or save local .png every ~3 minutes most of the day 
./launch_epaper.sh --local	# generate local .png
./launch_epaper.sh -v 		# enable STDOUT logging
```

### 🔒 Security Note
`config/keys.json` holds your Spotify client secrets and OpenWeatherMap key — never commit it. It's untracked and listed in `.gitignore`; `make setup` creates it from the empty `config/keys.json.example` template, and the setup page on your phone fills it in. If the clock ever needs a new key, add the empty field to `keys.json.example`.

**Updating a clone from when `config/keys.json` was tracked:** git will refuse the pull, or delete the file, so move your keys aside first:
```bash
cp config/keys.json ~/keys.json.bak
git checkout -- config/keys.json
git pull
cp ~/keys.json.bak config/keys.json
```

If you're picking up this repo from a clone/fork made before this note was added: check whether `config/keys.json` is tracked in git history (`git log --all -- config/keys.json`). If it is, treat any credentials that were ever committed as compromised — regenerate the Spotify app secret at the [Spotify Dashboard](https://developer.spotify.com/dashboard) and the key at [OpenWeatherMap](https://home.openweathermap.org/api_keys), then `git rm --cached config/keys.json` so it stops being tracked going forward.

### ⌛ Install Guide
- We presume you have a headless Raspberry Pi (I use a Zero W 2) with Waveshare's 4.2inch ePaper display attached via GPIO and SPI enabled via `raspi-config`.
- Clone this repository and run the automated setup:
	```bash
	git clone https://github.com/alexthescott/ePaper-Spotify-Clock
	cd ePaper-Spotify-Clock
	make setup
	```
	`make setup` will (idempotently, safe to re-run):
	- create a Python virtualenv (`.venv`) and install `requirements.txt`
	- install system packages (`system-deps`: git, python3-pil, python3-numpy, imagemagick, RPi.GPIO, spidev)
	- clone and install Waveshare's e-Paper driver library from [waveshare/e-Paper](https://github.com/waveshare/e-Paper) (`waveshare` target — not on PyPI, pulled straight from their repo)
	- copy `config/keys.json.example` to `config/keys.json` if it doesn't already exist (never overwrites an existing config)
	- generate and install a systemd unit (`epaper-clock.service`), enabling it on boot (does not start it yet — see next steps)

	Running `make setup` on a non-Pi/non-Linux machine automatically skips the Pi-only steps (`system-deps`, `waveshare`, `systemd`) with a warning, so you can still use it to set up a local dev venv.
- Start the clock, then [set it up from your phone](#-set-it-up-from-your-phone):
	```bash
	sudo systemctl start epaper-clock
	```
- If the screen stays blank, check on it with `systemctl status epaper-clock` or `journalctl -u epaper-clock -f`. The same logs are kept in `cache/clock.log`. After the first `make setup`, the Pi may need a reboot before the display responds.

### 📲 Set it up from your phone
A clock without keys shows a QR code. Scan it with a phone on the **same Wi-Fi as the clock**, and the page walks you through three steps:

<p align="center">
	<img src="docs/images/setup.png" width="400" alt="The clock's screen before it's set up, with a QR code, an address and a 6-digit code">
	<img src="docs/images/setup-phone.png" width="240" alt="The first setup page on a phone, with settings for people, the screen and the weather">
</p>

1. **Your clock:** one or two people and their names, colors, album art side, 12- or 24-hour time, moon hours, zip code, and °F or °C.
2. **Keys:** the page links to both sites. The clock tries the keys before saving them.
	- A Spotify app for each person, from the [Spotify Dashboard](https://developer.spotify.com/dashboard). Select **Web API**, and paste in the Redirect URI the page gives you.
	- A free [OpenWeatherMap key](https://home.openweathermap.org/api_keys).
3. **Spotify login:** log in and tap **Agree**. The clock restarts and shows your music. This step can wait: the clock then shows a login code instead.

You can change all of this later: see [Changing settings from a phone](#-changing-settings-from-a-phone).

**Without a phone:** fill in `config/keys.json` and `config/display_settings.json` before starting the clock. Each Spotify app needs this Redirect URI, including the final slash: `https://alexthescott.github.io/ePaper-Spotify-Clock/`. Then log in with `make reauth`, and `make reauth ARGS=--secondary` for a second user.

### 📱 Changing settings from a phone
On the same Wi-Fi, open the clock's address, such as `http://192.168.1.50:8080` or `http://<pi-host>.local:8080`. The clock shows a 6-digit code for 5 minutes. Enter it to change anything you picked during setup. The clock restarts to use the changes.

- **If you lose the address,** unplug the clock and plug it back in. It shows a QR code for the page for 2 minutes, unless it's waiting for a Spotify login.
- **Who can use it:** anyone on your network who can read the clock's screen. Five wrong codes lock it for a minute.
- **Keys** cross your Wi-Fi unencrypted, because the clock can't have an HTTPS certificate, so don't enter them on guest or shared Wi-Fi. Saved keys are never sent back to a phone.
- **To turn it off,** add `"phone_settings": {"settings_page": false}` to `config/display_settings.json` and restart the clock. A clock without keys still shows the setup page.

### 🧪 Development
- For local development/testing without ePaper hardware: `make local-test` (equivalent to `python3 main.py --local`), which renders to `test_output/clock_output.png` via the automatic hardware-unavailable fallback.
- To run the tests: `make test`. They need no display, network or real credentials. The relay page's tests are skipped without Node.js.
- To time every critical flow: `make benchmark`. With the clock stopped, `benchmarks/panel.py` times the real display.
- To change the songs on the [project page](https://alexthescott.github.io/ePaper-Spotify-Clock/), edit the lists in `tools/site_screens.py` and run `.venv/bin/python tools/site_screens.py`. It needs the packages in `requirements-dev.txt`.

### 🔤 Fonts
`ePaperFonts/Nintendo-DS-BIOS.ttf` includes extra glyphs (accented Latin, Cyrillic, Japanese, Korean) from [Galmuri9](https://github.com/quiple/galmuri), used under the SIL Open Font License (`ePaperFonts/Galmuri-LICENSE.txt`). `tools/extend_font.py` is the script that added them.

### 🔁 Logging back in to Spotify
Spotify logins expire **180 days after you authorize the app**, however often the clock refreshes its access token. When that happens, or if it has no saved login, the clock shows a QR code:

<p align="center">
	<img src="docs/images/login.png" width="400">
</p>

1. Scan the code with a phone on the **same Wi-Fi as the clock**.
2. Log in to Spotify if asked, and check that it's the right account.
3. Tap **Agree**. The clock goes back to showing music shortly after. (From 9pm to 6am it shows the moon instead, unless you're listening to something. Between 2am and 6am the code itself is hidden behind the moon.)

Only the logged-out user's half of the screen changes. The other half keeps showing the second user's music, or the forecast in single-user mode. If both users are logged out, they log in one after the other.

For the last 14 days before a login expires, the bottom bar counts down, e.g. `! REAUTH 9D`. To renew early, run `make reauth` on the Pi and scan the code it prints. Add `ARGS=--secondary` for the second user.

**Updating from a version that used an SSH tunnel:** run `make deps` before restarting the service, since there's a new dependency, and add the Redirect URI from [Set it up from your phone](#-set-it-up-from-your-phone) to each Spotify app.

#### How it works
Spotify only redirects to HTTPS addresses, or to `127.0.0.1`, which on a phone means the phone itself. So the login goes through a small static page, [`docs/index.html`](docs/index.html), hosted on GitHub Pages:

1. The QR code opens the clock's own address, such as `http://192.168.1.50:8081/`.
2. The clock redirects the phone to Spotify, with its address and a random one-time value in the `state` field.
3. Spotify sends the phone to the page, which reads the address from `state` and forwards the phone to the clock.
4. The clock checks the one-time value, then trades the login code for a token.

The page keeps no list of clocks, so any number of them can share it. It only forwards to private network addresses. The login code does pass through GitHub Pages, but can't be used without your client secret, which never leaves the Pi. Logins use the first free port from 8080 to 8089, which is usually 8081 because the settings page has 8080. That port is only open while someone is logging in.

#### If the phone can't reach the clock
Guest Wi-Fi often stops devices from talking to each other. From a computer with SSH access, open a tunnel instead, run `make reauth` in that session, and open `http://127.0.0.1:8081/` on the computer:
```bash
ssh -L 8081:127.0.0.1:8081 <pi-user>@<pi-host>
```
If `make reauth` prints a port other than 8081, use that port in both the `ssh` command and the address.

#### Hosting your own page
In your fork, go to **Settings → Pages** and deploy from the `main` branch's `/docs` folder. Add the page's address as a Redirect URI in your Spotify app, and to `config/display_settings.json`:
```json
"spotify_settings": {
	"reauth_page": "https://<you>.github.io/ePaper-Spotify-Clock/"
}
```

### Inspiration
Conceptually, this project wouldn't exist without having seen first, Brett van Zuiden's 2020 [UpNext project](https://brettcvz.com/projects/6-upnext) + Jon Ashcroft's [Now Playing](https://ashcroft.dev/blog/now-playing-screen-spotify-raspberry-pi-es6/) project
