from __future__ import annotations

import os
import shutil
import subprocess
from getpass import getpass
from typing import Any

import keyring

from .errors import VideoRuntimeError


SERVICE = "seedance-video-runtime"
CREDENTIALS: dict[str, dict[str, tuple[str, str]]] = {
    "ark": {"api_key": ("ark_api_key", "ARK_API_KEY")},
    "minimax": {"api_key": ("minimax_api_key", "MINIMAX_API_KEY")},
    "wanxiang": {"api_key": ("dashscope_api_key", "DASHSCOPE_API_KEY")},
    "vidu": {"api_key": ("vidu_api_key", "VIDU_API_KEY")},
    "kling": {
        "access_key": ("kling_access_key", "KLING_ACCESS_KEY"),
        "secret_key": ("kling_secret_key", "KLING_SECRET_KEY"),
    },
}


def _dreamina_binary() -> str | None:
    configured = os.getenv("DREAMINA_CLI_BIN")
    if configured and os.path.isfile(configured):
        return os.path.abspath(configured)
    return shutil.which(configured or "dreamina")


def dreamina_auth(action: str, *, headless: bool = False) -> dict[str, Any]:
    if action not in {"login", "relogin", "logout"}:
        raise VideoRuntimeError("Dreamina auth action must be login, relogin, or logout")
    binary = _dreamina_binary()
    if binary is None:
        raise VideoRuntimeError(
            "dreamina CLI not found; install it from https://jimeng.jianying.com/cli "
            "or set DREAMINA_CLI_BIN"
        )
    args = [binary, action]
    if headless:
        if action == "logout":
            raise VideoRuntimeError("Dreamina logout does not support --headless")
        args.append("--headless")
    completed = subprocess.run(args, check=False)
    if completed.returncode:
        raise VideoRuntimeError(f"dreamina {action} failed with exit code {completed.returncode}")
    return {
        "provider": "dreamina",
        "action": action,
        "succeeded": True,
        "authorization_complete": action == "logout" or not headless,
    }


def dreamina_checklogin(device_code: str, poll: int = 30) -> dict[str, Any]:
    if not device_code.strip():
        raise VideoRuntimeError("Dreamina device_code must not be empty")
    if poll < 1 or poll > 600:
        raise VideoRuntimeError("Dreamina checklogin poll must be 1-600 seconds")
    binary = _dreamina_binary()
    if binary is None:
        raise VideoRuntimeError(
            "dreamina CLI not found; install it from https://jimeng.jianying.com/cli "
            "or set DREAMINA_CLI_BIN"
        )
    completed = subprocess.run(
        [
            binary,
            "login",
            "checklogin",
            f"--device_code={device_code.strip()}",
            f"--poll={poll}",
        ],
        check=False,
    )
    if completed.returncode:
        raise VideoRuntimeError(
            f"dreamina login checklogin failed with exit code {completed.returncode}"
        )
    return {
        "provider": "dreamina",
        "action": "checklogin",
        "succeeded": True,
        "authorization_complete": True,
    }


def _dreamina_status() -> dict[str, Any]:
    binary = _dreamina_binary()
    if binary is None:
        return {
            "configured": False,
            "fields": {
                "oauth_session": {"configured": False, "source": "missing_cli"},
            },
        }
    try:
        completed = subprocess.run(
            [binary, "user_credit"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {
            "configured": False,
            "fields": {
                "oauth_session": {"configured": False, "source": "status_check_failed"},
            },
        }
    configured = completed.returncode == 0
    return {
        "configured": configured,
        "fields": {
            "oauth_session": {
                "configured": configured,
                "source": "dreamina_oauth" if configured else "missing_login",
            },
        },
    }


def _credential_spec(provider: str, field: str | None) -> tuple[str, str, str]:
    fields = CREDENTIALS.get(provider)
    if fields is None:
        raise VideoRuntimeError(f"Unknown provider: {provider}")
    if field is None:
        if len(fields) != 1:
            raise VideoRuntimeError(
                f"{provider} requires an explicit credential field: {', '.join(fields)}"
            )
        field = next(iter(fields))
    if field not in fields:
        raise VideoRuntimeError(
            f"Unknown {provider} credential field {field}; expected one of: {', '.join(fields)}"
        )
    key_name, env_name = fields[field]
    return field, key_name, env_name


def get_credential(provider: str, field: str | None = None, required: bool = True) -> str | None:
    field, key_name, env_name = _credential_spec(provider, field)
    value = os.getenv(env_name) or keyring.get_password(SERVICE, key_name)
    if required and not value:
        field_hint = f" --field {field}" if len(CREDENTIALS[provider]) > 1 else ""
        raise VideoRuntimeError(
            f"Missing {provider}/{field} credential; run `seedance-video auth set {provider}{field_hint}` "
            f"or temporarily set {env_name}"
        )
    return value


def get_api_key(provider: str, required: bool = True) -> str | None:
    return get_credential(provider, "api_key", required)


def set_credential(provider: str, field: str | None = None, value: str | None = None) -> str:
    field, key_name, _env_name = _credential_spec(provider, field)
    secret = value if value is not None else getpass(f"{provider} {field}: ")
    if not secret.strip():
        raise VideoRuntimeError("Credential must not be empty")
    keyring.set_password(SERVICE, key_name, secret.strip())
    return field


def set_api_key(provider: str, value: str | None = None) -> None:
    set_credential(provider, "api_key", value)


def auth_status() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for provider, fields in CREDENTIALS.items():
        field_status: dict[str, dict[str, str | bool]] = {}
        for field, (key_name, env_name) in fields.items():
            env = os.getenv(env_name)
            try:
                stored = keyring.get_password(SERVICE, key_name) if not env else None
            except keyring.errors.KeyringError:
                stored = None
            field_status[field] = {
                "configured": bool(env or stored),
                "source": "environment" if env else ("credential_manager" if stored else "missing"),
            }
        result[provider] = {
            "configured": all(value["configured"] for value in field_status.values()),
            "fields": field_status,
        }
    result["dreamina"] = _dreamina_status()
    return result
