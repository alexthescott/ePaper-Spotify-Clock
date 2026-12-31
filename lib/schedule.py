"""When the clock does things. Hours are on a 24-hour clock."""

# At night the clock shows the moon instead, except while someone is listening
# and for a while after they stop. These are the hours until someone picks others
# on the settings page, which saves them in config/display_settings.json.
NIGHT_START_HOUR = 21
NIGHT_END_HOUR = 6  # dark mode ends here too
MUSIC_GRACE_SECONDS = 15 * 60
NIGHT_REDRAW_SECONDS = 30 * 60  # clears ghosting from the minute updates, and moves the stars

# Until this hour a login code stays up instead of the moon, for clocks set up at night
LOGIN_CODE_HIDDEN_HOUR = 2

# Dark mode starts this long after sunset
DARK_AFTER_SUNSET_SECONDS = 24 * 60

# After the Pi is plugged in, the settings page's address shows for a while. A
# Pi Zero can need a few minutes to start and join the Wi-Fi
ADDRESS_SECONDS = 2 * 60
JUST_PLUGGED_IN_SECONDS = 5 * 60

WEATHER_REFRESH_SECONDS = 15 * 60

# By day, the time changes this often between full refreshes
TICKS_PER_FULL_REFRESH = 2

# A full refresh flashes the whole screen, so skipping through songs only
# causes one a minute
MIN_SECONDS_BETWEEN_FULL_REFRESHES = 60

# How long to wait after something went wrong, by day and at night
RETRY_SECONDS = 30
NIGHT_RETRY_SECONDS = 5 * 60
