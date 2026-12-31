"""The pages the clock serves to a phone. Plain forms, which also work without JavaScript."""
from html import escape
from typing import Dict, Iterable, List, Optional, Tuple

from lib.settings_file import END_HOURS, LONGEST_NAME, SPOTIFY_FIELDS, START_HOURS, WEATHER_FIELD, Form

Mistakes = Dict[str, str]
NONCE = "%NONCE%"  # the server fills it in, so that only these scripts run

STYLE = """
@font-face{font-family:Clock;src:url(/clock.woff) format("woff")}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:#fff;color:#000;font:17px/1.45 system-ui,sans-serif}
main{max-width:480px;margin:auto}
h1,h2,p,fieldset{margin:0}
h1,h2{font-family:Clock,system-ui,sans-serif;font-weight:400;line-height:1}
h1{font-size:48px}h2{font-size:32px}
header,section{padding:24px 20px;border-bottom:3px solid;display:grid;gap:18px}
header{gap:8px;padding-bottom:18px}
section:last-of-type{border:0}
small,.help{font-size:15px;color:#444}
b,label,legend{font-weight:600}
fieldset{border:0;padding:0;min-width:0}legend{padding:0;margin-bottom:6px}
.field{display:grid;gap:6px;min-width:0}
input:not([type=radio]),select{width:100%;height:50px;padding:0 12px;border:2px solid;border-radius:0;background:#fff;color:#000;font:17px ui-monospace,Menlo,monospace}
select{appearance:none;background:#fff url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='14' height='9'%3E%3Cpath d='M1 1l6 6 6-6' fill='none' stroke='%23000' stroke-width='2'/%3E%3C/svg%3E") no-repeat right 12px center}
.wrong{padding:10px 12px;background:#000;color:#fff;font-size:15px;font-weight:600}
.wrong a{color:inherit}
.pick,.pair{display:flex}.pick{gap:8px}.pair{gap:12px}.pair>*{flex:1}
.pick label{flex:1;position:relative;cursor:pointer}
.pick input{position:absolute;opacity:0}
.pick span{display:flex;align-items:center;justify-content:center;gap:7px;height:50px;border:2px solid #8a8a8a;font-weight:400;white-space:nowrap}
.pick span::before{content:"";flex:none;width:18px;height:18px;border:2px solid #767676;border-radius:50%}
.pick input:checked+span{border:3px solid #000;font-weight:700}
.pick input:checked+span::before{border-color:#000;background:#000;box-shadow:inset 0 0 0 3px #fff}
.row{display:flex;align-items:center;justify-content:space-between;gap:12px}
.row>:first-child{min-width:0;overflow-wrap:anywhere}
code{font:14px/1.4 ui-monospace,Menlo,monospace;overflow-wrap:anywhere}
a{color:inherit}
.go,.small{display:grid;place-items:center;font:600 17px system-ui,sans-serif;text-decoration:none;border:2px solid #000;border-radius:0;cursor:pointer}
.go{width:100%;height:54px;background:#000;color:#fff}
.small{height:44px;padding:0 16px;background:#fff;color:#000;white-space:nowrap;font-size:16px}
.link{font-weight:600;min-height:44px;display:flex;align-items:center}
:focus-visible,.pick input:focus-visible+span{outline:3px solid #000;outline-offset:3px}
"""


def _page(title: str, body: str, step: str = "", script: str = "") -> str:
    script = f"<script nonce='{NONCE}'>{script}</script>" if script else ""
    step = f"<small>{step}</small>" if step else ""
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{title}</title><style>{STYLE}</style></head>"
        f"<body><main><header>{step}<h1>{title}</h1></header>{body}</main>{script}</body></html>")


# ---- Pieces ----------------------------------------------------------------------------------------
def _section(*pieces: str) -> str:
    return f"<section>{''.join(pieces)}</section>"


def _wrong(message: Optional[str]) -> str:
    return f"<div class='wrong' role='alert'>{escape(message)}</div>" if message else ""


def _field(name: str, label: str, value: str = "", mistake: Optional[str] = None, help_text: str = "", more: str = "") -> str:
    help_text = f"<div class='help'>{escape(help_text)}</div>" if help_text else ""
    return (
        f"<div class='field' id='{name}-field'><label for='{name}'>{escape(label)}</label>{help_text}"
        f"<input id='{name}' name='{name}' value='{escape(value)}' autocomplete='off' autocapitalize='off' spellcheck='false' {more}>"
        f"{_wrong(mistake)}</div>")


def _pick(name: str, label: str, chosen: str, options: Iterable[Tuple[str, str]]) -> str:
    choices = "".join(
        f"<label><input type='radio' name='{name}' value='{value}'{' checked' if value == chosen else ''}><span>{text}</span></label>"
        for value, text in options)
    return f"<fieldset><legend>{label}</legend><div class='pick'>{choices}</div></fieldset>"


def _hour_list(name: str, label: str, chosen: str, hours: Iterable[int]) -> str:
    options = "".join(
        f"<option value='{hour}'{' selected' if str(hour) == chosen else ''}>{(hour - 1) % 12 + 1} {'am' if hour < 12 else 'pm'}</option>"
        for hour in hours)
    return f"<div class='field'><label for='{name}'>{label}</label><select id='{name}' name='{name}'>{options}</select></div>"


def _button(text: str) -> str:
    return f"<button class='go'>{escape(text)}</button>"


def _form(action: str, *pieces: str) -> str:
    return f"<form method='post' action='{action}'>{''.join(pieces)}</form>"


# ---- Getting in ------------------------------------------------------------------------------------
# The QR code for a first start carries the code after a #, which browsers keep to themselves
UNLOCK_SCRIPT = """
const code = location.hash.slice(1), form = document.getElementById("unlock");
if (/^\\d{6}$/.test(code)) {
  history.replaceState(null, "", "/");
  form.code.value = code;
  form.submit();
} else if (!form.dataset.tried) {
  fetch("/code", {method: "POST", redirect: "manual"});
}
"""


def code_page(mistake: Optional[str] = None) -> str:
    tried = "data-tried='1'" if mistake else ""
    return _page("Enter the code", (
        f"<form id='unlock' method='post' action='/unlock' {tried}>"
        + _section(
            "<p>It's on your clock's screen, or will be in a few seconds. It proves you're in the room, "
            "so nobody else on this Wi-Fi can change your clock.</p>",
            _field("code", "6-digit code", mistake=mistake, more="inputmode='numeric' maxlength='7' required"))
        + _section(_button("Continue")) + "</form>"
        + ("" if not mistake else _section(_form("/code", "<button class='small'>Show a new code</button>")))
        + "<noscript><section><form method='post' action='/code'><button class='small'>Show the code</button></form></section></noscript>"),
        script=UNLOCK_SCRIPT)


# ---- Settings --------------------------------------------------------------------------------------
PEOPLE_SCRIPT = """
const second = document.getElementById("name_2-field");
const update = () => { second.hidden = document.querySelector("[name=people]:checked").value === "one"; };
document.querySelectorAll("[name=people]").forEach((choice) => choice.addEventListener("change", update));
update();
"""


def _people(form: Form, mistakes: Mistakes) -> List[str]:
    limit = f"maxlength='{LONGEST_NAME}'"
    return [
        _pick("people", "Who uses it?", form["people"], (("one", "One person"), ("two", "Two people"))),
        _field("name_1", "Your name", form["name_1"], mistakes.get("name_1"), "Shown above your music.", limit),
        _field("name_2", "The other person's name", form["name_2"], mistakes.get("name_2"), more=limit),
    ]


def _place(form: Form, mistakes: Mistakes) -> List[str]:
    return [
        _field("zip_code", "Zip code", form["zip_code"], mistakes.get("zip_code"),
               "For the weather. US only. Leave it blank to guess from your internet connection.", "inputmode='numeric' maxlength='5'"),
        _pick("unit", "Temperature", form["unit"], (("f", "°F"), ("c", "°C"))),
    ]


def _screen(form: Form) -> List[str]:
    return [
        _pick("dark", "White on black", form["dark"], (("never", "Never"), ("sunset", "At night"), ("always", "Always"))),
        _pick("side", "Album art, with one person", form["side"], (("left", "Left"), ("right", "Right"))),
        _pick("hours", "Time", form["hours"], (("12", "6:40 pm"), ("24", "18:40"))),
        "<div class='pair'>" + _hour_list("night_start", "Moon from", form["night_start"], START_HOURS)
        + _hour_list("night_end", "until", form["night_end"], END_HOURS) + "</div>",
    ]


def first_settings_page(form: Form, mistakes: Mistakes) -> str:
    return _page("Your clock", _form(
        "/settings", _section("<h2>People</h2>", *_people(form, mistakes)), _section("<h2>Screen</h2>", *_screen(form)),
        _section("<h2>Weather</h2>", *_place(form, mistakes)), _section(_button("Next: keys"))),
        step="Step 1 of 3", script=PEOPLE_SCRIPT)


def settings_page(form: Form, mistakes: Mistakes, logins: List[Tuple[str, str, str]]) -> str:
    """logins has everyone's (key prefix, name, status)."""
    login_rows = "".join(
        f"<div class='row'><div><b>{escape(name)}'s Spotify login</b><br><small>{escape(status)}</small></div>"
        f"<a class='small' href='/login/start?user={whose}'>Log in again</a></div>" for whose, name, status in logins)
    return _page("Settings", _wrong("Something below needs fixing. Nothing was saved." if mistakes else None) + _form(
        "/settings",
        _section("<h2>People</h2>", *_people(form, mistakes), login_rows),
        _section("<h2>Screen</h2>", *_screen(form)),
        _section("<h2>Weather</h2>", *_place(form, mistakes)),
        _section(
            "<h2>Keys</h2>",
            "<div class='row'><div><b>Spotify and weather keys</b><br><small>Saved, and never shown again</small></div>"
            "<a class='small' href='/keys'>Replace</a></div>"),
        _section("<small>The clock restarts to use your changes. That takes about half a minute.</small>", _button("Save"))),
        script=PEOPLE_SCRIPT)


# ---- Keys ------------------------------------------------------------------------------------------
# navigator.clipboard only exists on HTTPS pages
COPY_SCRIPT = """
document.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", () => {
  const text = document.getElementById(button.dataset.copy);
  getSelection().selectAllChildren(text);
  button.textContent = document.execCommand("copy") ? "Copied" : "Copy it by hand";
}));
"""


def keys_page(people: List[Tuple[str, str]], typed: Form, saved: Form, mistakes: Mistakes, redirect_uri: str, step: str = "") -> str:
    """
    people has everyone's (key prefix, name). Keys that were typed but not saved
    yet are filled in again. Saved ones never leave the clock.
    """
    def key_field(field: str, label: str) -> str:
        more = "placeholder='Saved. Leave blank to keep it.'" if saved[field] else ""
        return _field(field, label, typed.get(field, ""), mistakes.get(field), more=more)

    def spotify(whose: str, name: str) -> str:
        client_id, secret = SPOTIFY_FIELDS[whose]
        return _section(
            f"<h2>{'Spotify' if len(people) == 1 else 'Spotify for ' + escape(name)}</h2>",
            "" if len(people) == 1 else "<p>Each person needs their own app.</p>",
            "<p>Create an app and pick <b>Web API</b>.</p>",
            "<a class='link' href='https://developer.spotify.com/dashboard' target='_blank' rel='noopener'>Open the Spotify dashboard</a>",
            "<div><b>Paste this in as its Redirect URI</b><div class='row'>"
            f"<code id='uri-{whose}'>{escape(redirect_uri)}</code>"
            f"<button type='button' class='small' data-copy='uri-{whose}'>Copy</button></div></div>",
            key_field(client_id, "Client ID"), key_field(secret, "Client secret"))

    bad_zip = mistakes.get("zip_code")
    return _page("Some keys didn't work" if mistakes else "Keys", _form(
        "/keys",
        f"<div class='wrong' role='alert'>{escape(bad_zip)} <a href='/settings'>Change it</a></div>" if bad_zip else "",
        *(spotify(whose, name) for whose, name in people),
        _section(
            "<h2>Weather</h2>",
            "<a class='link' href='https://home.openweathermap.org/api_keys' target='_blank' rel='noopener'>Get a free OpenWeatherMap key</a>",
            key_field(WEATHER_FIELD, "API key")),
        _section(
            "<small>Nothing is saved until every key works. Keys cross your Wi-Fi unencrypted, then stay on the clock, "
            "so don't do this on guest or shared Wi-Fi.</small>", _button("Check keys"))),
        step=step, script=COPY_SCRIPT)


# ---- Logging in to Spotify, and the end ------------------------------------------------------------
def login_page(whose: str, name: str, step: str = "") -> str:
    name = escape(name)
    return _page("Log in to Spotify", _section(
        f"<p>Spotify opens next. Check that it's {name}'s account, then tap <b>Agree</b>. You'll come straight back here.</p>",
        "<p>The login lasts 180 days. After that, the clock shows a new code to scan.</p>")
        + _section(
            f"<a class='go' href='/login/start?user={whose}'>Log in as {name}</a>",
            _form("/later", "<button class='small'>Do this later</button>"),
            "<small>If you do it later, the clock shows a code to scan.</small>"),
        step=step)


def done_page(addresses: List[str], is_first_start: bool) -> str:
    links = "".join(f"<b><code>{escape(address)}</code></b>" for address in addresses)
    title, next_up = ("Your clock is ready", "then play something on Spotify") if is_first_start else ("Saved", "then look at the clock")
    return _page(title, _section(f"<p>The clock is restarting with your changes. Give it about half a minute, {next_up}.</p>")
        + _section("<h2>Change things later</h2>", "<p>On this Wi-Fi, open this address. Save it to your home screen to find it again. If you lose it, unplug the clock and plug it back in to see it.</p>", links))


def logged_in_page() -> str:
    return _page("You're logged in", _section("<p>The clock shows your music again shortly.</p>", "<a class='link' href='/'>Back to settings</a>"))


def message_page(message: str) -> str:
    return _page("Clock", _section(f"<p>{escape(message)}</p>"))
