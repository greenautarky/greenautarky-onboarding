"""Resident-facing texts of the account step, in the resident's language.

The wizard page shows the server's ``message`` as it is, so a message in the
wrong language is a message the resident cannot act on (Odoo #2287: an English
401 and an English "Too many attempts" on a German device). German is the
product default; ``en`` is the only other language the wizard offers.
"""

from __future__ import annotations

from typing import Any

_DE = {
    "wrong_password": (
        "Mit dieser E-Mail-Adresse gibt es auf diesem Gerät bereits ein Konto. "
        "Geben Sie das Passwort ein, das Sie dafür gewählt haben."
    ),
    "rate_limited": (
        "Zu viele Versuche. Bitte warten Sie {wait} und versuchen Sie es dann erneut."
    ),
    "fields_required": "Bitte füllen Sie Name, E-Mail-Adresse und Passwort aus.",
    "password_too_short": "Das Passwort muss mindestens {min} Zeichen lang sein.",
    "credential_failed": (
        "Das Konto konnte nicht angelegt werden. Bitte versuchen Sie es erneut."
    ),
    "account_exists": (
        "Auf diesem Gerät wurde bereits ein Konto angelegt ({hint}). Melden Sie "
        "sich mit dieser Adresse an oder ersetzen Sie das Konto."
    ),
    "account_exists_other": (
        "Auf diesem Gerät wurde bereits ein Konto angelegt ({hint}). Melden Sie "
        "sich mit dieser Adresse an; ein zweites Konto wird nicht angelegt."
    ),
    "pin_required": "Bitte geben Sie zuerst die PIN von Ihrem Geräteaufkleber ein.",
    "step_timeout": (
        "Das hat zu lange gedauert. Bitte versuchen Sie es in einem Moment erneut."
    ),
    "text_not_shown": (
        "Der Text zu dieser Einwilligung wurde nicht angezeigt. Bitte laden Sie "
        "die Seite neu und lesen Sie ihn, bevor Sie zustimmen."
    ),
}
_EN = {
    "wrong_password": (
        "An account with this address already exists on this device. Enter the "
        "password you chose for it."
    ),
    "rate_limited": "Too many attempts. Please wait {wait} and try again.",
    "fields_required": "Please fill in name, e-mail address and password.",
    "password_too_short": "The password must have at least {min} characters.",
    "credential_failed": "The account could not be created. Please try again.",
    "account_exists": (
        "An account was already created on this device ({hint}). Sign in with "
        "that address or replace the account."
    ),
    "account_exists_other": (
        "An account was already created on this device ({hint}). Sign in with "
        "that address; a second account is not created."
    ),
    "pin_required": "Please enter the PIN from your device label first.",
    "step_timeout": "That took too long. Please try again in a moment.",
    "text_not_shown": (
        "The text for this consent was not shown. Please reload the page and "
        "read it before you agree."
    ),
}


def lang_of(value: Any) -> str:
    """``"en"`` for English, else the German default."""
    return "en" if str(value or "").strip().lower().startswith("en") else "de"


def wait_phrase(seconds: int, lang: str) -> str:
    """``"3 Minuten"`` / ``"3 minutes"``, rounded up, at least a minute."""
    minutes = max(1, -(-int(seconds) // 60))
    if lang == "en":
        return f"{minutes} minute" + ("" if minutes == 1 else "s")
    return f"{minutes} " + ("Minute" if minutes == 1 else "Minuten")


def msg(key: str, lang: str = "de", **kw: Any) -> str:
    table = _EN if lang == "en" else _DE
    return table[key].format(**kw)
