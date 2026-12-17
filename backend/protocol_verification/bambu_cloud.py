"""Bambu cloud account helpers for the cloud transport of the Bambu contract suite.

From the community documentation of Bambu's cloud API (OpenBambuAPI, `cloud-http.md`), NOT from Bambu: the suite's cloud checks
(B-10 and the cloud connect in B-01) are what confirm it. Everything here is read-only except `login`, which only asks for a
token (and, when the account requires it, has Bambu email a one-time code).

  token   POST {api}/v1/user-service/user/login {"account", "password"}  -> {"accessToken"} or {"loginType": "verifyCode"};
          with a code: POST .../user/sendemail/code {"email", "type": "codeLogin"}, then login with {"account", "code"}
  user id GET  {api}/v1/design-user-service/my/preference                -> {"uid"}       (MQTT username: u_<uid>)
  devices GET  {api}/v1/iot-service/api/user/bind                        -> {"devices": [{"dev_id", "online", ...}]}

Nothing is stored: the runner passes the token to the suite through the environment of the one pytest run.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

REGIONS = {                                      # region -> (HTTP API, MQTT broker)
    "us": ("https://api.bambulab.com", "us.mqtt.bambulab.com"),
    "cn": ("https://api.bambulab.cn", "cn.mqtt.bambulab.com"),
}
SECRET_KEYS = {"dev_access_code", "access_code", "accessToken", "refreshToken", "token"}


class CloudError(RuntimeError):
    pass


def api_base(region: str) -> str:
    return REGIONS[region][0]


def broker(region: str) -> str:
    return REGIONS[region][1]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _json(r: httpx.Response, what: str) -> dict[str, Any]:
    if r.status_code >= 400:
        raise CloudError(f"{what}: HTTP {r.status_code} {r.text[:200]}")
    try:
        body = r.json()
    except ValueError as exc:
        raise CloudError(f"{what}: not JSON: {r.text[:200]}") from exc
    if not isinstance(body, dict):
        raise CloudError(f"{what}: unexpected body {body!r:.200}")
    return body


def login(region: str, account: str, password: str, ask_code: Callable[[], str]) -> str:
    """An access token for the account. When Bambu answers `loginType: verifyCode` it emails a code; `ask_code()` reads it."""
    base = api_base(region)
    body = _json(httpx.post(f"{base}/v1/user-service/user/login", json={"account": account, "password": password}, timeout=20),
                 "login")
    if body.get("accessToken"):
        return str(body["accessToken"])
    if body.get("loginType") == "verifyCode":
        _json(httpx.post(f"{base}/v1/user-service/user/sendemail/code", json={"email": account, "type": "codeLogin"},
                         timeout=20), "send login code")
        body = _json(httpx.post(f"{base}/v1/user-service/user/login", json={"account": account, "code": ask_code().strip()},
                                timeout=20), "login with code")
        if body.get("accessToken"):
            return str(body["accessToken"])
    if body.get("loginType") == "tfa":
        raise CloudError("this account uses two-factor authentication, which this helper does not do: pass --token instead")
    raise CloudError(f"login gave no token (keys: {sorted(body)})")


def user_id(region: str, token: str) -> str:
    body = _json(httpx.get(f"{api_base(region)}/v1/design-user-service/my/preference", headers=_headers(token), timeout=20),
                 "user preference")
    uid = body.get("uid")
    if uid in (None, ""):
        raise CloudError(f"no uid in the preference reply (keys: {sorted(body)})")
    return str(uid)


def bound_devices(region: str, token: str) -> list[dict[str, Any]]:
    body = _json(httpx.get(f"{api_base(region)}/v1/iot-service/api/user/bind", headers=_headers(token), timeout=20),
                 "bound devices")
    devices = body.get("devices")
    if not isinstance(devices, list):
        raise CloudError(f"no device list in the bind reply (keys: {sorted(body)})")
    return devices


def redact(value: Any) -> Any:
    """`value` with every secret-looking key's value replaced, for notes and captures."""
    if isinstance(value, dict):
        return {k: ("<redacted>" if k in SECRET_KEYS and v else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value
