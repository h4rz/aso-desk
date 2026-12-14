"""Settings, read once from environment variables. Every one has a default,
so the desk runs with none set. See the README's "Configuration" table.
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name, default=None):
    v = os.environ.get(name, "").strip()
    return v or default


# Where desk.sqlite, the Apple Ads session file and the request lock live.
DATA_DIR = Path(_env("ASO_DESK_DATA_DIR", str(ROOT / "data"))).expanduser()

# The web app. Comma-separate several addresses to listen on more than one
# (an address that isn't up yet, like a VPN's, is retried every 30 s).
HOSTS = [h.strip() for h in _env("ASO_DESK_HOST", "127.0.0.1").split(",") if h.strip()]
PORT = int(_env("ASO_DESK_PORT", "9090"))

# The daily run starts at this hour (local time), or at the first start after it.
DAILY_HOUR = int(_env("ASO_DESK_DAILY_HOUR", "6"))

# Apple Ads web sign-in (optional; for Apple's exact popularity).
APPLE_ID = _env("ASO_DESK_APPLE_ID")  # the Apple ID's email; on macOS the Keychain item's account is used if unset
KEYCHAIN_SERVICE = _env("ASO_DESK_KEYCHAIN_SERVICE", "aso-desk-apple-ads")
PASSWORD_FILE = _env("ASO_DESK_APPLE_PASSWORD_FILE")  # a chmod-600 file holding only the password
ADS_APP_ID = _env("ASO_DESK_ADS_APP_ID")  # app id sent as context with popularity reads; default: your first app
# "Connect Apple Ads" in the app takes the password over HTTP. It is refused unless the
# request comes from this machine (the API has no login), or this is set to 1.
ALLOW_REMOTE_CONNECT = _env("ASO_DESK_ALLOW_REMOTE_CONNECT") == "1"
# Optional: also POST "a 2FA code is needed" to this URL (an ntfy topic or any webhook).
NOTIFY_URL = _env("ASO_DESK_NOTIFY_URL")

# Optional: the `asc` CLI (App Store Connect + Apple Ads API), read-only.
USE_ASC = _env("ASO_DESK_USE_ASC", "auto")  # auto = use it when it's on PATH; 0 = never
ADS_ORG_ID = _env("ASO_DESK_ADS_ORG_ID")  # Apple Ads account id, for `asc ads` (weekly lists, suggestions)

# Tests: never send a request to Apple.
OFFLINE = _env("ASO_DESK_OFFLINE") == "1"


def budget():
    """Apple requests allowed per rolling 24 hours (read each time, so tests can change it)."""
    return int(_env("ASO_DESK_BUDGET", "1000"))

