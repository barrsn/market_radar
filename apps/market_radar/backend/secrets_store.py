"""Local encrypted secret storage for broker credentials (Windows DPAPI).

Secrets are encrypted with the Windows Data Protection API (DPAPI), scoped to
the current Windows user account, and written under ``%LOCALAPPDATA%``,
outside the repository and outside git. Only ciphertext ever touches disk.

Honest scope of what this protects against:
- A copy of the repo, a backup, a shared zip, or a different Windows account
  all see only ciphertext. `CryptUnprotectData` fails outside this user's
  Windows profile.
- The plaintext is written to disk for the shortest possible time: the `set`
  command encrypts it immediately after reading the masked prompt and never
  writes it anywhere unencrypted.

What this does NOT protect against, and never claims to: code that runs as
this same Windows user and calls the same `CryptUnprotectData` API this
module calls can decrypt the same file. That includes this server process,
and it includes a coding agent (such as Claude Code) that has file and shell
access to this machine in an interactive session — such an agent could, in
principle, run the same decrypt call this module runs. DPAPI is not a sandbox
against your own logged-in account.

The real boundary this design gives you is upstream of storage: run `set` in
a terminal you control and type the secret at its masked prompt yourself. The
plaintext then never appears in a file an agent reads or writes, a shell
command an agent issues, or this session's transcript. That is the property
that actually matters here, and it holds regardless of what encrypts the
file afterwards.
"""
from __future__ import annotations

import argparse
import ctypes
import getpass
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

APP_DESCRIPTION = "market_radar"


def secrets_root() -> Path:
    """The directory secrets are encrypted into.

    `MARKET_RADAR_SECRETS_ROOT` is an explicit, Market-Radar-specific override: when set,
    it is used verbatim as the secrets directory, in place of the real per-user DPAPI
    location under `%LOCALAPPDATA%`. This exists so the test suite can redirect only this
    app's secret storage without touching `LOCALAPPDATA` itself -- which is also read by
    unrelated caches/config paths (see backend/tvremix_import.py::default_runtime_root)
    that have no business being redirected just because a secrets test is running.

    This repository's own runtime code must never set this variable -- it is read-only
    from here. Only a human operator or a test harness sets it. When unset, behavior is
    exactly what it was before this override existed: the real DPAPI location.
    """
    override = os.environ.get("MARKET_RADAR_SECRETS_ROOT")
    if override:
        root = Path(override)
    else:
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or str(Path.home())
        root = Path(base) / "algotds" / "market_radar" / "secrets"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _secret_path(name: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(name).strip().lower())
    if not safe:
        raise ValueError("secret name must contain at least one letter, digit, - or _")
    return secrets_root() / f"{safe}.dpapi"


def available() -> bool:
    return sys.platform == "win32"


# -- DPAPI via ctypes (no third-party dependency; ctypes is in the standard library) ----
if available():
    import ctypes.wintypes as wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob), wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob), wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _CRYPTPROTECT_UI_FORBIDDEN = 0x01  # never show a Windows prompt from a background server

    def _to_blob(data: bytes) -> tuple[_DataBlob, Any]:
        buf = ctypes.create_string_buffer(data, len(data))
        blob = _DataBlob(cbData=len(data), pbData=ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        return blob, buf  # caller must keep `buf` alive as long as `blob` is used

    def _from_blob(blob: _DataBlob) -> bytes:
        try:
            return ctypes.string_at(blob.pbData, blob.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(blob.pbData, wintypes.HLOCAL))

    def dpapi_protect(data: bytes, description: str = APP_DESCRIPTION) -> bytes:
        in_blob, _keep = _to_blob(data)
        out_blob = _DataBlob()
        ok = _crypt32.CryptProtectData(ctypes.byref(in_blob), description, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        if not ok:
            raise OSError(f"CryptProtectData failed (error {ctypes.get_last_error()})")
        return _from_blob(out_blob)

    def dpapi_unprotect(data: bytes) -> bytes:
        in_blob, _keep = _to_blob(data)
        out_blob = _DataBlob()
        ok = _crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        if not ok:
            raise OSError(f"CryptUnprotectData failed (error {ctypes.get_last_error()}) — usually a different Windows user or machine than the one that encrypted it")
        return _from_blob(out_blob)
else:  # pragma: no cover - this app targets Windows; keep imports importable elsewhere
    def dpapi_protect(data: bytes, description: str = APP_DESCRIPTION) -> bytes:
        raise OSError("secret storage requires Windows DPAPI (crypt32); not available on this platform")

    def dpapi_unprotect(data: bytes) -> bytes:
        raise OSError("secret storage requires Windows DPAPI (crypt32); not available on this platform")


def _harden_permissions(path: Path) -> None:
    """Best effort: restrict the file to the current Windows account. Never fatal."""
    if not available():
        return
    try:
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{os.environ.get('USERNAME', '')}:F"],
                        capture_output=True, timeout=5, check=False)
    except OSError:
        pass


@dataclass(frozen=True)
class SecretInfo:
    name: str
    fields: tuple[str, ...]
    updated_at: str


def save_secret(name: str, fields: dict[str, str]) -> SecretInfo:
    """Encrypt and store ``fields`` (e.g. ``{"key_id": ..., "secret_key": ...}``) under ``name``."""
    from .schemas import iso_utc, utc_now  # local import: keeps this module importable standalone

    clean = {str(k): str(v) for k, v in fields.items() if str(v).strip()}
    if not clean:
        raise ValueError("at least one non-empty field is required")
    payload = json.dumps({"fields": clean, "updated_at": iso_utc(utc_now())}, separators=(",", ":")).encode("utf-8")
    path = _secret_path(name)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(dpapi_protect(payload, description=f"{APP_DESCRIPTION}:{name}"))
    os.replace(tmp, path)
    _harden_permissions(path)
    return SecretInfo(name=name, fields=tuple(sorted(clean)), updated_at=json.loads(payload)["updated_at"])


def load_secret(name: str) -> dict[str, str] | None:
    """None on any failure (no secret saved, wrong account, or no home/LOCALAPPDATA
    resolvable) — this is an optional credential source, never a hard requirement."""
    try:
        path = _secret_path(name)
        if not path.is_file():
            return None
        payload = json.loads(dpapi_unprotect(path.read_bytes()))
        return payload.get("fields")
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
        return None


def delete_secret(name: str) -> bool:
    path = _secret_path(name)
    if not path.is_file():
        return False
    path.unlink()
    return True


def list_secrets() -> list[SecretInfo]:
    """Names, field names and update times only — values are never read back here."""
    out = []
    for path in sorted(secrets_root().glob("*.dpapi")):
        try:
            payload = json.loads(dpapi_unprotect(path.read_bytes()))
        except (OSError, ValueError, json.JSONDecodeError):
            out.append(SecretInfo(name=path.stem, fields=(), updated_at="unreadable"))
            continue
        out.append(SecretInfo(name=path.stem, fields=tuple(sorted(payload.get("fields", {}))), updated_at=payload.get("updated_at", "?")))
    return out


# --------------------------------------------------------------------------
# CLI: run this yourself, in your own terminal — never through a coding agent.
#
#   python -m backend.secrets_store set alpaca
#   python -m backend.secrets_store set tradier --fields token
#   python -m backend.secrets_store status
#   python -m backend.secrets_store remove alpaca
#
# Every value is read with getpass (no echo, not in shell history) and goes
# straight to the local encrypted file. Nothing is printed back, logged, or
# sent anywhere. Run `set` yourself: piping or scripting it for you defeats
# the point, because the secret would then pass through whatever ran it.
# --------------------------------------------------------------------------
KNOWN_BROKERS = {"alpaca": ("key_id", "secret_key")}


def _cmd_set(args: argparse.Namespace) -> int:
    if not available():
        print("Secret storage needs Windows (DPAPI/crypt32); this platform is not supported.")
        return 1
    fields = args.fields or list(KNOWN_BROKERS.get(args.name, ()))
    if not fields:
        print(f"No default fields for {args.name!r}. Pass --fields, e.g. --fields key_id secret_key")
        return 1
    print(f"Setting {args.name!r} ({', '.join(fields)}). Values are hidden as you type and never echoed.")
    values = {}
    for field in fields:
        value = getpass.getpass(f"  {field}: ")
        if value.strip():
            values[field] = value
    if not values:
        print("Nothing entered; not saving.")
        return 1
    info = save_secret(args.name, values)
    print(f"Saved {info.name!r} ({', '.join(info.fields)}) at {info.updated_at}, encrypted to your Windows account.")
    return 0


def _cmd_status(_args: argparse.Namespace) -> int:
    secrets = list_secrets()
    if not secrets:
        print("No secrets stored.")
        return 0
    print(f"{'name':<16} {'fields':<28} updated_at")
    for item in secrets:
        print(f"{item.name:<16} {', '.join(item.fields):<28} {item.updated_at}")
    return 0


def _cmd_remove(args: argparse.Namespace) -> int:
    removed = delete_secret(args.name)
    print(f"Removed {args.name!r}." if removed else f"No secret named {args.name!r}.")
    return 0


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.secrets_store", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    set_parser = sub.add_parser("set", help="store or replace a secret")
    set_parser.add_argument("name", help="secret name, e.g. alpaca")
    set_parser.add_argument("--fields", nargs="+", help="field names to prompt for (defaults are known for alpaca)")
    set_parser.set_defaults(func=_cmd_set)
    status_parser = sub.add_parser("status", help="list stored secret names and field names (never values)")
    status_parser.set_defaults(func=_cmd_status)
    remove_parser = sub.add_parser("remove", help="delete a stored secret")
    remove_parser.add_argument("name")
    remove_parser.set_defaults(func=_cmd_remove)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(_main())
