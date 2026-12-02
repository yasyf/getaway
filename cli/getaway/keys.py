import os
import re
import subprocess
from pathlib import Path

from getaway import paths, prefs

_OP_PREFIX = "op://"
_KEY_RE = re.compile(r"[!-~]+")
_KEYCHAIN_ITEM_NOT_FOUND = 44
_UNQUOTABLE_REF_CHARS = frozenset('"\\\n')


class AuthError(Exception):
    """No usable API credential could be resolved."""


def _op_read(ref: str) -> str:
    # errors="replace": a UnicodeDecodeError would embed the raw output in its repr;
    # replacement chars fail the printable-ASCII check in validate() instead.
    try:
        result = subprocess.run(
            ["op", "read", ref], capture_output=True, text=True, errors="replace"
        )
    except FileNotFoundError:
        raise AuthError("1Password CLI (op) not found on PATH") from None
    if result.returncode != 0:
        raise AuthError("failed to resolve the API key from the configured 1Password reference")
    return result.stdout.strip()


def _keychain_service(env_var: str) -> str:
    return f"getaway {env_var}"


def _security(argv: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["security", *argv], input=stdin, capture_output=True, text=True, errors="replace"
        )
    except FileNotFoundError:
        raise AuthError("macOS security CLI not found on PATH") from None


def _cache_lock_path(env_var: str) -> Path:
    return paths.getaway_home() / f"keychain-{env_var}"


def _keychain_read(env_var: str, ref: str) -> str | None:
    result = _security(["find-generic-password", "-s", _keychain_service(env_var), "-a", ref, "-w"])
    if result.returncode == _KEYCHAIN_ITEM_NOT_FOUND:
        return None
    if result.returncode != 0:
        raise AuthError("failed to read the cached API key from the macOS Keychain")
    return result.stdout.strip()


def _keychain_store(env_var: str, ref: str, key: str) -> None:
    # security -i reads the command from stdin, keeping the key out of argv (and so out of ps);
    # -X takes it hex-encoded so no character of it is parsed as command syntax.
    command = (
        f'add-generic-password -U -s "{_keychain_service(env_var)}" -a "{ref}" '
        f"-X {key.encode().hex()}\n"
    )
    if _security(["-i"], stdin=command).returncode != 0:
        raise AuthError("failed to cache the API key in the macOS Keychain")


def _keychain_delete(env_var: str, ref: str) -> None:
    result = _security(["delete-generic-password", "-s", _keychain_service(env_var), "-a", ref])
    if result.returncode not in (0, _KEYCHAIN_ITEM_NOT_FOUND):
        raise AuthError("failed to evict the cached API key from the macOS Keychain")


def validate(key: str, service: str) -> str:
    """Require ``key`` to be printable ASCII without whitespace, never echoing it on failure."""
    if not _KEY_RE.fullmatch(key):
        raise AuthError(f"resolved {service} API key must be printable ASCII without whitespace")
    return key


def resolve(env_var: str, prefs_key: str, service: str) -> str:
    """Resolve the API key for ``service`` from ``env_var``, else the preferences 1Password ref.

    A key read through 1Password is cached in the macOS login Keychain under the ref, so later
    calls read it without a 1Password prompt; a changed ref misses the cache. A cache miss takes
    an exclusive file lock and re-reads the Keychain inside it, so concurrent cold starts prompt
    1Password once; a cache hit takes no lock.
    """
    key = os.environ.get(env_var)
    if key:
        return validate(key, service)
    # load_or_empty tolerates a missing file / absent ref (both -> None, env fallback).
    ref = prefs.load_or_empty().get(prefs_key)
    if not ref:
        raise AuthError(f"no {service} API key: set {env_var} or a preferences {prefs_key}")
    if not ref.startswith(_OP_PREFIX):
        raise AuthError(f"preferences {prefs_key} must be a 1Password op:// reference")
    if _UNQUOTABLE_REF_CHARS.intersection(ref):
        raise AuthError(
            "the 1Password reference contains a double quote, backslash, or newline, "
            "which the macOS Keychain cache cannot quote"
        )
    cached = _keychain_read(env_var, ref)
    if cached is not None:
        return validate(cached, service)
    with paths.locked(_cache_lock_path(env_var)):
        cached = _keychain_read(env_var, ref)
        if cached is not None:
            return validate(cached, service)
        key = validate(_op_read(ref), service)
        _keychain_store(env_var, ref, key)
    return key


def forget(env_var: str, prefs_key: str) -> None:
    """Evict the Keychain-cached key the API rejected, so the next resolve re-reads 1Password."""
    if os.environ.get(env_var):
        return
    ref = prefs.load_or_empty().get(prefs_key)
    if ref:
        _keychain_delete(env_var, ref)
