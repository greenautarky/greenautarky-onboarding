"""The admin-bypass cookie, in ONE place.

While the onboarding is pending, the server-side IndexView patch answers every
frontend path with a 302 to the wizard unless the request carries
`ga_bypass=1`. Two doors set it: `GET /admin` and a successful ADMIN login
through the fleet-manager's signed link (`/api/ga_remote_login`). Both go
through `set_bypass_cookie`, so their attributes cannot drift apart.

The cookie grants nothing by itself: it only lifts the wizard redirect (and
flips `completed` in the status view). IndexView serves just the frontend
shell; every API and websocket call still needs a Home Assistant token.
"""

from __future__ import annotations

from aiohttp import web

BYPASS_COOKIE = "ga_bypass"
BYPASS_MAX_AGE_S = 3600  # GET /admin
#: Console login: must equal OPERATOR_SESSION_MS in ga-onboarding-redirect.js
#: (pinned by tests/test_console_login_bypass_cookie.py).
CONSOLE_BYPASS_MAX_AGE_S = 12 * 3600


def set_bypass_cookie(
    response: web.StreamResponse, max_age: int = BYPASS_MAX_AGE_S
) -> None:
    """Mirror IndexView's cookie shape (frontend/__init__.py)."""
    response.set_cookie(
        BYPASS_COOKIE,
        "1",
        max_age=max_age,
        httponly=True,
        samesite="Lax",
        path="/",
    )


def clear_bypass_cookie(response: web.StreamResponse) -> None:
    """Drop it again (the test-user view must be what the resident sees)."""
    response.del_cookie(BYPASS_COOKIE, path="/")
