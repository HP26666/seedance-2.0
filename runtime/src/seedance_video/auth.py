from __future__ import annotations

import os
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
    return result
