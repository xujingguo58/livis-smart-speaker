#!/usr/bin/env python3
"""Fetch Codex plan usage from the ChatGPT backend (docs/codex-usage-sync.md §4).

The endpoint is undocumented and may change; all parsing lives in this module
so a shape change only breaks this file. Tokens from ~/.codex/auth.json are
never logged or written anywhere.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

AUTH_PATH = "~/.codex/auth.json"
USAGE_URL = "https://chatgpt.com/backend-api/codex/usage"
# Below this the CLI-side refresh (running codex once) is the only fix, so skip.
MIN_TOKEN_SECONDS = 300


class UsageError(Exception):
    """Raised when this cycle must be skipped; the device keeps its last value."""


def _load_auth():
    path = os.path.expanduser(AUTH_PATH)
    try:
        with open(path) as f:
            auth = json.load(f)
    except (OSError, ValueError) as e:
        raise UsageError(f"auth.json unreadable: {e}")
    tokens = auth.get("tokens") if isinstance(auth.get("tokens"), dict) else auth
    token = tokens.get("access_token")
    account = tokens.get("account_id") or auth.get("account_id")
    if not token:
        raise UsageError("auth.json has no access token; run codex login")
    return token, account


def _token_expiry(token):
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return int(json.loads(base64.urlsafe_b64decode(payload)).get("exp", 0))
    except Exception:
        return 0


def fetch_quota(now=None):
    """Return the quota payload dict (§5), or raise UsageError."""
    now = int(now if now is not None else time.time())
    token, account = _load_auth()
    expiry = _token_expiry(token)
    if expiry and expiry - now < MIN_TOKEN_SECONDS:
        raise UsageError(
            f"access token expires in {expiry - now}s; run codex once to refresh")

    request = urllib.request.Request(
        USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": "livis-codex-ble/0.1",
        },
    )
    if account:
        request.add_header("chatgpt-account-id", str(account))
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response)
    except urllib.error.HTTPError as e:
        raise UsageError(f"usage endpoint HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise UsageError(f"usage endpoint failed: {e}")

    rate_limit = data.get("rate_limit") or {}
    primary = rate_limit.get("primary_window") or {}
    secondary = rate_limit.get("secondary_window") or {}
    try:
        five_percent = 100 - int(primary["used_percent"])
        weekly_percent = 100 - int(secondary["used_percent"])
        # reset_after_seconds is authoritative; the server's reset_at is encoded
        # as local wall time and is wrong by the local UTC offset.
        five_reset = now + int(primary["reset_after_seconds"])
        weekly_reset = now + int(secondary["reset_after_seconds"])
    except (KeyError, TypeError, ValueError) as e:
        raise UsageError(f"unexpected rate_limit shape: {e}")
    if not (0 <= five_percent <= 100 and 0 <= weekly_percent <= 100):
        raise UsageError(f"percents out of range: {five_percent}/{weekly_percent}")
    return {
        "k": "quota", "v": 1, "t": now,
        "f": five_percent, "w": weekly_percent,
        "fr": five_reset, "wr": weekly_reset,
    }
