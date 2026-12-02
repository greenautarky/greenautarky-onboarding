"""The resident's own Wi-Fi route (Odoo #2227).

What matters here is what must NOT happen, so half of this file is the negative
half:

  * the credentials never leave the request file: not into the onboarding
    store (ga_manager reads it and the fleet-manager hears from ga_manager),
    not into a log line, not into any API answer;
  * nobody but a master user or an administrator can queue anything;
  * a hostile SSID or password is data: it is only ever JSON in a 0600 file;
  * a request the host never takes does not linger with the password in it;
  * the privacy notice must be confirmed, at its current version.

The host half (verified join, rollback on a wrong password or a Wi-Fi without
internet, the uplink priority) is tests/ga_tests/customer_wifi in the OS repo.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import time
from pathlib import Path
from typing import Any

import pytest
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER

from greenautarky_site import customer_wifi as cw
from greenautarky_site.const import DOMAIN, MASTER_USERS_FILE

SSID = "Casa Müller 5G"
PSK = "tr0ub4dor&3-Xyz;$(id)"


class _FakeStore:
    def __init__(self) -> None:
        self.saved: dict[str, Any] | None = None

    async def async_save(self, data: dict[str, Any]) -> None:
        self.saved = json.loads(json.dumps(data))


class _Req:
    def __init__(self, hass, body=None, user=None, raw=None) -> None:
        self.app = {"hass": hass}
        self._body = body
        self._raw = raw
        self._items = {"hass_user": user}

    async def json(self) -> Any:
        if self._raw is not None:
            raise ValueError("bad json")
        return self._body

    def __getitem__(self, k: str) -> Any:
        return self._items[k]


def _body(resp) -> dict[str, Any]:
    return json.loads(resp.body)


@pytest.fixture
def secrets_dir(hass, tmp_path, monkeypatch) -> Path:
    d = tmp_path / "greenautarky_secrets"
    monkeypatch.setattr(cw, "_secrets_dir", lambda _hass: d)
    return d


@pytest.fixture
def seeded(hass, secrets_dir):
    st: dict[str, Any] = {"completed": True}
    store = _FakeStore()
    hass.data[DOMAIN] = {"store": store, "state": st}
    return st, store


async def _ensure_provider(hass) -> None:
    if any(p.type == "homeassistant" for p in hass.auth.auth_providers):
        return
    from homeassistant import auth as ha_auth

    hass.auth = await ha_auth.auth_manager_from_config(
        hass, [{"type": "homeassistant"}], []
    )


@pytest.fixture
async def master(hass):
    await _ensure_provider(hass)
    user = await hass.auth.async_create_user("Master", group_ids=[GROUP_ID_USER])
    p = Path(hass.config.path(MASTER_USERS_FILE))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"masters": [{"ha_user_id": user.id}]}))
    return user


@pytest.fixture
async def admin(hass):
    await _ensure_provider(hass)
    return await hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])


@pytest.fixture
async def plain_user(hass):
    await _ensure_provider(hass)
    # HA makes the FIRST user it ever creates the owner (an administrator):
    # create that one first so "Sub" is genuinely a plain user.
    await hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
    user = await hass.auth.async_create_user("Sub", group_ids=[GROUP_ID_USER])
    assert not user.is_admin
    return user


def _good(**over) -> dict[str, Any]:
    b = {
        "ssid": SSID,
        "psk": PSK,
        "notice_version": cw.NOTICE_VERSION,
        "accepted": True,
    }
    b.update(over)
    return b


async def _post(hass, user, body=None, raw=None):
    return await cw.GACustomerWifiView().post(_Req(hass, body, user, raw))


def _request(d: Path) -> dict[str, Any]:
    return json.loads((d / cw.REQUEST_FILE).read_text())


# ---------------------------------------------------------------- who may
async def test_a_master_can_queue_a_wifi(hass, seeded, secrets_dir, master):
    resp = await _post(hass, master, _good())
    assert resp.status == 202, resp.body
    req = _request(secrets_dir)
    assert req["op"] == "set" and req["v"] == 1
    assert req["ssid"] == SSID and req["psk"] == PSK
    assert _body(resp)["id"] == req["id"]


async def test_an_administrator_can_queue_a_wifi(hass, seeded, secrets_dir, admin):
    assert (await _post(hass, admin, _good())).status == 202


async def test_a_plain_user_cannot_and_nothing_is_written(
    hass, seeded, secrets_dir, plain_user
):
    resp = await _post(hass, plain_user, _good())
    assert resp.status == 403
    assert not (secrets_dir / cw.REQUEST_FILE).exists()
    assert (
        await cw.GACustomerWifiView().get(_Req(hass, user=plain_user))
    ).status == 403
    assert (
        await cw.GACustomerWifiView().delete(_Req(hass, user=plain_user))
    ).status == 403


# ------------------------------------------------------------- the notice
async def test_the_notice_must_be_confirmed(hass, seeded, secrets_dir, master):
    resp = await _post(hass, master, _good(accepted=False))
    assert resp.status == 400
    assert not (secrets_dir / cw.REQUEST_FILE).exists()
    assert (await _post(hass, master, _good(accepted="yes"))).status == 400


async def test_an_outdated_notice_version_is_refused(hass, seeded, secrets_dir, master):
    resp = await _post(hass, master, _good(notice_version=cw.NOTICE_VERSION - 1))
    assert resp.status == 409
    assert not (secrets_dir / cw.REQUEST_FILE).exists()


async def test_the_acknowledgement_is_recorded_without_the_credentials(
    hass, seeded, secrets_dir, master
):
    st, store = seeded
    await _post(hass, master, _good())
    rec = st["customer_wifi_notice"]
    assert rec["version"] == cw.NOTICE_VERSION and rec["accepted_at"]
    dumped = json.dumps(store.saved, ensure_ascii=False) + json.dumps(
        st, ensure_ascii=False
    )
    assert "Müller" not in dumped and "tr0ub4dor" not in dumped


async def test_the_notice_says_the_credentials_stay_on_the_device(hass, seeded, master):
    resp = await cw.GACustomerWifiView().get(_Req(hass, user=master))
    n = _body(resp)["notice"]
    assert n["version"] == cw.NOTICE_VERSION
    assert "nie an GreenAutarky" in n["text"]["de"]
    assert "never sent to GreenAutarky" in n["text"]["en"]
    # the 'works back' promise the resident is given
    assert "automatisch zurück" in n["text"]["de"]


# ------------------------------------------------------------ validation
@pytest.mark.parametrize(
    ("ssid", "psk", "code"),
    [
        ("", "correct horse", "ssid_missing"),
        (None, "correct horse", "ssid_missing"),
        ("x" * 33, "correct horse", "ssid_too_long"),
        ("a\nquit", "correct horse", "ssid_control_characters"),
        ("a\x00b", "correct horse", "ssid_control_characters"),
        ("a\x7fb", "correct horse", "ssid_control_characters"),
        ("ok", "", "psk_missing"),
        ("ok", "1234567", "psk_length"),
        ("ok", "x" * 64, "psk_length"),  # 64 non-hex
        ("ok", "correct\nquit horse", "psk_characters"),
        ("ok", "correct horsé", "psk_characters"),
        ("ok", " correct horse", "psk_edge_space"),
        ("ok", "correct horse ", "psk_edge_space"),
        (["a"], "correct horse", "ssid_missing"),
        ("ok", 12345678, "psk_missing"),
    ],
)
async def test_bad_input_is_refused_by_rule_not_by_value(
    hass, seeded, secrets_dir, master, ssid, psk, code
):
    resp = await _post(hass, master, _good(ssid=ssid, psk=psk))
    assert resp.status == 400
    assert _body(resp)["code"] == code
    assert not (secrets_dir / cw.REQUEST_FILE).exists()
    # the refusal never echoes what was typed
    assert (str(psk) not in resp.text) or not isinstance(psk, str) or len(psk) < 4


@pytest.mark.parametrize(
    ("ssid", "psk"),
    [
        (SSID, "correct horse battery"),
        ("a" * 32, "b" * 63),
        ("ä" * 16, "0123456789abcdef" * 4),  # 32 bytes, 64 hex
        ("a$(id);`x`\"b'", "p$(id)`id`;&|\\ x1"),
        ("x", "x" * 8),
    ],
)
async def test_normal_and_hostile_but_valid_input_is_accepted_as_data(
    hass, seeded, secrets_dir, master, ssid, psk
):
    resp = await _post(hass, master, _good(ssid=ssid, psk=psk))
    assert resp.status == 202, resp.body
    req = _request(secrets_dir)
    assert req["ssid"] == ssid and req["psk"] == psk  # byte for byte, no escaping


async def test_invalid_json_and_non_objects_are_400(hass, seeded, secrets_dir, master):
    assert (await _post(hass, master, raw="{")).status == 400
    assert (await _post(hass, master, body=["x"])).status == 400


# ------------------------------------------- credentials never leave the file
async def test_the_request_file_is_private_and_atomic(
    hass, seeded, secrets_dir, master
):
    await _post(hass, master, _good())
    f = secrets_dir / cw.REQUEST_FILE
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert stat.S_IMODE(secrets_dir.stat().st_mode) == 0o700
    assert not list(secrets_dir.glob(".*.tmp")), "a temp file was left behind"


async def test_nothing_is_logged_with_the_credentials(
    hass, seeded, secrets_dir, master, caplog
):
    caplog.set_level(logging.DEBUG)
    await _post(hass, master, _good())
    await cw.GACustomerWifiView().get(_Req(hass, user=master))
    await _post(hass, master, _good(psk="short"))
    assert "Müller" not in caplog.text
    assert "tr0ub4dor" not in caplog.text


async def test_no_api_answer_carries_the_password(hass, seeded, secrets_dir, master):
    answers = [
        (await _post(hass, master, _good())).text,
        (await cw.GACustomerWifiView().get(_Req(hass, user=master))).text,
    ]
    assert not any("tr0ub4dor" in a for a in answers)


async def test_a_second_request_while_one_is_pending_is_refused(
    hass, seeded, secrets_dir, master
):
    assert (await _post(hass, master, _good())).status == 202
    assert (await _post(hass, master, _good(ssid="other"))).status == 409
    assert (await cw.GACustomerWifiView().delete(_Req(hass, user=master))).status == 409


async def test_a_request_the_host_never_takes_is_deleted_with_its_password(
    hass, seeded, secrets_dir, master
):
    await _post(hass, master, _good())
    f = secrets_dir / cw.REQUEST_FILE
    old = time.time() - cw.REQUEST_STALE_S - 5
    os.utime(f, (old, old))
    snap = await hass.async_add_executor_job(cw._snapshot, hass)
    assert snap["host_unavailable"] is True and snap["pending"] is False
    assert not f.exists(), "the password stayed on disk"
    # and the resident can try again
    assert (await _post(hass, master, _good())).status == 202


async def test_a_fresh_request_is_not_deleted_early(hass, seeded, secrets_dir, master):
    await _post(hass, master, _good())
    snap = await hass.async_add_executor_job(cw._snapshot, hass)
    assert snap["pending"] is True and snap["host_unavailable"] is False
    assert (secrets_dir / cw.REQUEST_FILE).exists()


# ------------------------------------------------- state follows the host
def _host_answers(d: Path, req_id: str, state: str) -> None:
    (d / cw.REQUEST_FILE).unlink()
    (d / cw.RESULT_FILE).write_text(
        json.dumps(
            {"id": req_id, "state": state, "detail": "x", "at": "2026-12-02T00:00:00Z"}
        )
    )


async def test_a_connected_answer_makes_the_ssid_show_and_a_wrong_password_does_not(
    hass, seeded, secrets_dir, master
):
    r = await _post(hass, master, _good())
    _host_answers(secrets_dir, _body(r)["id"], "join_failed")
    snap = _body(await cw.GACustomerWifiView().get(_Req(hass, user=master)))
    assert snap["configured"] is False and snap["ssid"] is None
    assert snap["result"]["state"] == "join_failed"

    r = await _post(hass, master, _good())
    _host_answers(secrets_dir, _body(r)["id"], "connected")
    snap = _body(await cw.GACustomerWifiView().get(_Req(hass, user=master)))
    assert snap["configured"] is True and snap["ssid"] == SSID


async def test_no_internet_keeps_the_saved_wifi_visible(
    hass, seeded, secrets_dir, master
):
    r = await _post(hass, master, _good())
    _host_answers(secrets_dir, _body(r)["id"], "no_internet")
    snap = _body(await cw.GACustomerWifiView().get(_Req(hass, user=master)))
    assert snap["configured"] is True and snap["result"]["state"] == "no_internet"


async def test_forget_queues_a_forget_and_clears_the_ssid_when_confirmed(
    hass, seeded, secrets_dir, master
):
    r = await _post(hass, master, _good())
    _host_answers(secrets_dir, _body(r)["id"], "connected")
    await cw.GACustomerWifiView().get(_Req(hass, user=master))

    resp = await cw.GACustomerWifiView().delete(_Req(hass, user=master))
    assert resp.status == 202
    req = _request(secrets_dir)
    assert req["op"] == "forget" and "ssid" not in req and "psk" not in req
    _host_answers(secrets_dir, req["id"], "refused_last_uplink")
    snap = _body(await cw.GACustomerWifiView().get(_Req(hass, user=master)))
    assert snap["configured"] is True, "refused by the host: it is still saved"

    resp = await cw.GACustomerWifiView().delete(_Req(hass, user=master))
    _host_answers(secrets_dir, _request(secrets_dir)["id"], "forgotten")
    snap = _body(await cw.GACustomerWifiView().get(_Req(hass, user=master)))
    assert snap["configured"] is False


async def test_an_answer_to_an_older_request_is_not_taken_for_the_new_one(
    hass, seeded, secrets_dir, master
):
    r = await _post(hass, master, _good())
    _host_answers(secrets_dir, _body(r)["id"], "connected")
    await cw.GACustomerWifiView().get(_Req(hass, user=master))
    # a new request: the old result must be gone, not read as the answer
    await _post(hass, master, _good(ssid="Second"))
    snap = _body(await cw.GACustomerWifiView().get(_Req(hass, user=master)))
    assert snap["pending"] is True and snap["result"] is None
    assert snap["ssid"] == SSID  # not yet replaced


# -------------------------------------------------------------- the seam
def test_the_view_is_registered_and_authenticated():
    assert cw.GACustomerWifiView.requires_auth is True
    assert cw.GACustomerWifiView.url == "/api/greenautarky_site/wifi"
    src = (Path(cw.__file__).parent / "__init__.py").read_text()
    assert "GACustomerWifiView()" in src, "the view exists but is never registered"


def test_the_request_shape_matches_what_the_host_validates():
    """The OS helper's validator reads v/op/id/ssid/psk; pin the contract."""
    assert cw.REQUEST_SCHEMA_VERSION == 1
    assert cw.REQUEST_FILE == "customer-wifi-request.json"
    assert cw.RESULT_FILE == "customer-wifi-result.json"
    assert cw.SECRETS_DIR == ".storage/greenautarky_secrets"
