// Runs on the phone, after Spotify's login page. Spotify only redirects to
// HTTPS addresses, so it lands here, and this forwards the login to the clock.
// The clock's address arrives in `state`, which the clock wrote and Spotify
// passed through untouched. Nothing is stored or sent anywhere else.

// Only private and loopback addresses, so this page can't be used to bounce
// people to arbitrary sites. Keep in step with is_local() in lib/spotify_reauth.py.
function isLocal(host) {
  const match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!match) return false;
  const [a, b, c, d] = match.slice(1).map(Number);
  if ([a, b, c, d].some((octet) => octet > 255)) return false;
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
}

// The clock's callback URL for this login, or null if the link isn't valid.
function clockUrl(search) {
  const params = new URLSearchParams(search);
  const state = params.get("state") || "";
  const match = /^([\d.]+):(\d{1,5})~[\w-]+$/.exec(state);
  if (!match || !isLocal(match[1]) || Number(match[2]) < 1 || Number(match[2]) > 65535) return null;
  if (!params.get("code") && !params.get("error")) return null;

  const forwarded = new URLSearchParams({ state });
  for (const key of ["code", "error"]) {
    if (params.get(key)) forwarded.set(key, params.get(key));
  }
  return `http://${match[1]}:${match[2]}/callback?${forwarded}`;
}

if (typeof document !== "undefined") {
  const target = clockUrl(location.search);
  if (target) {
    document.getElementById("finish").href = target;
    document.getElementById("intro").hidden = true;
    document.getElementById("forward").hidden = false;
    location.replace(target);
  } else if (/[?&](state|code|error)=/.test(location.search)) {
    // Other parameters, such as ones added by link trackers, still get the project page.
    document.getElementById("intro").hidden = true;
    document.getElementById("invalid").hidden = false;
  }
}

if (typeof module !== "undefined") module.exports = { clockUrl };
