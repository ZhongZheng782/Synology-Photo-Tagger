"""Thin bridge integrating `synology_dsm_sdk` into Synology-Photo-Tagger.

Centralizes DSM HTTPS discovery, Auth v6 trusted-device enrollment/reuse,
and Fernet-encrypted credential persistence on top of `synology_dsm_sdk`,
while preserving backward compatibility with existing Photo-Tagger
`nas-schedule-credentials.enc` records (`base_url`/`device_id`) and
`Synology-Photo-Tagger` device binding.
"""
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
import requests
from synology_dsm_sdk import (
    APIError,
    Client,
    CredentialError,
    Credentials,
    DSMError,
    FernetProvider,
)

DEVICE_NAME = "Synology-Photo-Tagger"
SESSION_NAME = "SynologyPhotoTagger"


def configured_route_ip() -> str | None:
    value = os.environ.get("DSM_API_ROUTE_IP", "").strip()
    return value or None


def build_sdk_client(base_url: str, *, route_ip: str | None = None, allowed=()) -> Client:
    return Client(
        base_url,
        DEVICE_NAME,
        session_name=SESSION_NAME,
        allowed=allowed,
        route_ip=route_ip if route_ip is not None else configured_route_ip(),
    )


def sdk_discover(base_url: str, *, route_ip: str | None = None) -> tuple[requests.Session, str, dict]:
    """Discover DSM API catalog via `synology_dsm_sdk.Client.discover()` (verified HTTPS)."""
    client = build_sdk_client(base_url, route_ip=route_ip)
    try:
        client.discover()
        return client.http, "/webapi", client.catalog
    except Exception:
        client.http.close()
        raise


def sdk_login(
    base_url: str,
    username: str,
    password: str,
    *,
    otp_code: str = "",
    device_id: str = "",
    register_device: bool = False,
    route_ip: str | None = None,
) -> tuple[requests.Session, str, dict, str, str | None]:
    """Trusted-device enrollment or DID login powered by `synology_dsm_sdk.Client`."""
    client = build_sdk_client(base_url, route_ip=route_ip)
    try:
        client.discover()
        did = client.login(
            username,
            password,
            otp=otp_code or None,
            did=device_id or None,
            enroll=bool(register_device),
        )
        return client.http, "/webapi", client.catalog, client.sid, did
    except Exception:
        client.http.close()
        raise


def normalize_credential_record(payload: dict) -> dict:
    """Return Photo-Tagger's canonical credential dict from SDK (`origin`/`did`) or legacy payloads."""
    origin = (payload.get("origin") or payload.get("base_url") or "").rstrip("/")
    did = payload.get("did") or payload.get("device_id") or ""
    username = payload.get("username") or ""
    password = payload.get("password") or ""
    return {
        "base_url": origin,
        "username": username,
        "password": password,
        "device_id": did,
    }


def save_credentials_via_sdk(
    credential_path: str | Path,
    key_path: str | Path,
    credentials: dict,
) -> bool:
    """Persist credentials using `synology_dsm_sdk.FernetProvider` when possible."""
    origin = (credentials.get("origin") or credentials.get("base_url") or "").rstrip("/")
    username = credentials.get("username") or ""
    password = credentials.get("password") or ""
    did = credentials.get("did") or credentials.get("device_id") or ""
    if not all(isinstance(v, str) and v for v in (origin, username, password, did)):
        return False

    cred_path = Path(credential_path)
    key_file = Path(key_path)
    cred_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    provider = FernetProvider(cred_path, key_file, origin=origin, device_name=DEVICE_NAME)
    provider.save(Credentials(origin, DEVICE_NAME, username, password, did))
    return True


def load_credentials_via_sdk(
    credential_path: str | Path,
    key_path: str | Path,
    *,
    expected_origin: str | None = None,
) -> dict | None:
    """Load credentials via `FernetProvider`, falling back to legacy Photo-Tagger JSON."""
    cred_path = Path(credential_path)
    key_file = Path(key_path)
    if expected_origin:
        try:
            provider = FernetProvider(
                cred_path,
                key_file,
                origin=expected_origin.rstrip("/"),
                device_name=DEVICE_NAME,
            )
            c = provider.load()
            return normalize_credential_record(vars(c))
        except CredentialError:
            pass

    # Backward-compatible read for pre-SDK legacy Photo-Tagger credentials (`base_url`/`device_id`)
    # or when key is supplied via NAS_SCHEDULE_KEY env var.
    try:
        key_bytes = os.environ.get("NAS_SCHEDULE_KEY", "").encode("utf-8").strip()
        if not key_bytes:
            key_bytes = key_file.read_bytes().strip()
        if not key_bytes:
            return None
        raw = Fernet(key_bytes).decrypt(cred_path.read_bytes())
        payload = json.loads(raw)
    except (OSError, InvalidToken, ValueError, json.JSONDecodeError):
        return None
    return normalize_credential_record(payload) if isinstance(payload, dict) else None


__all__ = [
    "APIError",
    "CredentialError",
    "Credentials",
    "DEVICE_NAME",
    "DSMError",
    "SESSION_NAME",
    "build_sdk_client",
    "configured_route_ip",
    "load_credentials_via_sdk",
    "normalize_credential_record",
    "save_credentials_via_sdk",
    "sdk_discover",
    "sdk_login",
]
