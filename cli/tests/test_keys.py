import json
import threading
import traceback
import types
from pathlib import Path

import pytest
from _keychain import FakeKeychain

from getaway import keys, paths, prefs
from getaway.keys import AuthError

ENV_VAR = "EXAMPLE_API_KEY"
PREFS_KEY = "example_op_ref"
SERVICE = "example"
OP_REF = "op://Vault/example/credential"
KEYCHAIN_SERVICE = f"getaway {ENV_VAR}"


def _resolve() -> str:
    return keys.resolve(ENV_VAR, PREFS_KEY, SERVICE)


def _write_prefs_ref(ref: str) -> None:
    # example_op_ref is not a template key, so set_patch would reject it; write it
    # into an initialized doc directly instead.
    prefs.init()
    doc = json.loads(paths.prefs_path().read_text())
    doc[PREFS_KEY] = ref
    paths.prefs_path().write_text(json.dumps(doc))


def _forbidden(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("neither prefs nor op may be touched")


def _rendered(exc: BaseException) -> str:
    return "".join(traceback.format_exception(exc))


def test_env_key_wins_without_touching_prefs_or_op(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, "env-example-key")
    monkeypatch.setattr(keys.prefs, "load_or_empty", _forbidden)
    monkeypatch.setattr(keys.subprocess, "run", _forbidden)
    assert _resolve() == "env-example-key"


def test_missing_env_and_prefs_names_both_sources(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    message = str(excinfo.value)
    assert ENV_VAR in message
    assert PREFS_KEY in message


def test_non_op_ref_rejected_without_echoing(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref("Vault/example/credential")
    monkeypatch.setattr(keys.subprocess, "run", _forbidden)
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    assert "Vault/example/credential" not in str(excinfo.value)


def test_keychain_miss_reads_op_and_caches_the_key_off_argv(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    captured: dict[str, object] = {}

    def _fake_op(argv: list[str], **kwargs: object) -> object:
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return types.SimpleNamespace(returncode=0, stdout="example_resolved_secret\n", stderr="")

    keychain.op = _fake_op
    assert _resolve() == "example_resolved_secret"
    assert captured["argv"] == ["op", "read", OP_REF]
    assert captured["kwargs"] == {"capture_output": True, "text": True, "errors": "replace"}
    assert keychain.items == {(KEYCHAIN_SERVICE, OP_REF): "example_resolved_secret"}
    find = ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", OP_REF, "-w"]
    assert keychain.calls == [
        (find, None),
        (find, None),
        (
            ["security", "-i"],
            f'add-generic-password -U -s "{KEYCHAIN_SERVICE}" -a "{OP_REF}" '
            f"-X {b'example_resolved_secret'.hex()}\n",
        ),
    ]


@pytest.mark.parametrize(
    ("cached_ref", "expected_key", "expected_op_calls", "expected_items"),
    [
        pytest.param(
            OP_REF,
            "example_cached_secret",
            [],
            {(KEYCHAIN_SERVICE, OP_REF): "example_cached_secret"},
            id="hit-skips-op",
        ),
        pytest.param(
            "op://Vault/retired/credential",
            "example_op_secret",
            [["op", "read", OP_REF]],
            {
                (KEYCHAIN_SERVICE, "op://Vault/retired/credential"): "example_cached_secret",
                (KEYCHAIN_SERVICE, OP_REF): "example_op_secret",
            },
            id="changed-ref-misses",
        ),
    ],
)
def test_keychain_cache_is_keyed_by_the_op_ref(
    getaway_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    keychain: FakeKeychain,
    cached_ref: str,
    expected_key: str,
    expected_op_calls: list[list[str]],
    expected_items: dict[tuple[str, str], str],
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    keychain.items[(KEYCHAIN_SERVICE, cached_ref)] = "example_cached_secret"
    op_calls: list[list[str]] = []

    def _fake_op(argv: list[str], **_kwargs: object) -> object:
        op_calls.append(argv)
        return types.SimpleNamespace(returncode=0, stdout="example_op_secret\n", stderr="")

    keychain.op = _fake_op
    assert _resolve() == expected_key
    assert op_calls == expected_op_calls
    assert keychain.items == expected_items


def test_cache_hit_takes_no_lock(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    keychain.items[(KEYCHAIN_SERVICE, OP_REF)] = "example_cached_secret"
    monkeypatch.setattr(keys.paths, "locked", _forbidden)
    assert _resolve() == "example_cached_secret"


def test_cold_start_waits_on_a_peers_lock_and_reuses_its_cached_key(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    missed = threading.Event()
    fake_run = keychain.run

    def _signal_miss(argv: list[str], **kwargs: object) -> object:
        result = fake_run(argv, **kwargs)
        if argv[1] == "find-generic-password":
            missed.set()
        return result

    monkeypatch.setattr(keys.subprocess, "run", _signal_miss)
    resolved: list[str] = []
    with paths.locked(keys._cache_lock_path(ENV_VAR)):
        worker = threading.Thread(target=lambda: resolved.append(_resolve()))
        worker.start()
        assert missed.wait(timeout=5)
        keychain.items[(KEYCHAIN_SERVICE, OP_REF)] = "example_peer_secret"
    worker.join(timeout=5)
    assert resolved == ["example_peer_secret"]
    assert (getaway_home / f"keychain-{ENV_VAR}.lock").exists()
    assert [argv[1] for argv, _ in keychain.calls] == [
        "find-generic-password",
        "find-generic-password",
    ]


def test_forget_evicts_so_the_next_resolve_rereads_op(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    keychain.items[(KEYCHAIN_SERVICE, OP_REF)] = "example_rejected_secret"
    keys.forget(ENV_VAR, PREFS_KEY)
    assert keychain.items == {}
    keychain.op = lambda *_a, **_k: types.SimpleNamespace(
        returncode=0, stdout="example_rotated_secret\n", stderr=""
    )
    assert _resolve() == "example_rotated_secret"
    assert keychain.items == {(KEYCHAIN_SERVICE, OP_REF): "example_rotated_secret"}


@pytest.mark.parametrize(
    ("env_key", "ref", "expected_items"),
    [
        pytest.param(
            "env-example-key",
            OP_REF,
            {(KEYCHAIN_SERVICE, OP_REF): "example_cached_secret"},
            id="env-key-was-rejected",
        ),
        pytest.param(
            None, None, {(KEYCHAIN_SERVICE, OP_REF): "example_cached_secret"}, id="no-ref"
        ),
        pytest.param(
            None,
            "op://Vault/other/credential",
            {(KEYCHAIN_SERVICE, OP_REF): "example_cached_secret"},
            id="other-ref-absent",
        ),
    ],
)
def test_forget_leaves_a_cache_the_rejected_key_did_not_come_from(
    getaway_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    keychain: FakeKeychain,
    env_key: str | None,
    ref: str | None,
    expected_items: dict[tuple[str, str], str],
) -> None:
    if env_key is None:
        monkeypatch.delenv(ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(ENV_VAR, env_key)
    if ref is not None:
        _write_prefs_ref(ref)
    keychain.items[(KEYCHAIN_SERVICE, OP_REF)] = "example_cached_secret"
    keys.forget(ENV_VAR, PREFS_KEY)
    assert keychain.items == expected_items


@pytest.mark.parametrize(
    ("verb", "returncode", "expected_message"),
    [
        pytest.param(
            "find-generic-password",
            51,
            "failed to read the cached API key from the macOS Keychain",
            id="read",
        ),
        pytest.param(
            "add-generic-password",
            2,
            "failed to cache the API key in the macOS Keychain",
            id="store",
        ),
    ],
)
def test_keychain_failure_raises_without_leaking(
    getaway_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    keychain: FakeKeychain,
    verb: str,
    returncode: int,
    expected_message: str,
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    keychain.failures[verb] = returncode
    keychain.op = lambda *_a, **_k: types.SimpleNamespace(
        returncode=0, stdout="example_resolved_secret\n", stderr=""
    )
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    assert str(excinfo.value) == expected_message
    rendered = _rendered(excinfo.value)
    assert OP_REF not in rendered
    assert "example_resolved_secret" not in rendered


@pytest.mark.parametrize(
    "ref",
    [
        'op://Vault/exa"mple/credential',
        "op://Vault/exa\\mple/credential",
        "op://Vault/exa\nmple/credential",
    ],
    ids=["double-quote", "backslash", "newline"],
)
def test_unquotable_ref_fails_before_any_keychain_or_op_call(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain, ref: str
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(ref)
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    assert str(excinfo.value) == (
        "the 1Password reference contains a double quote, backslash, or newline, "
        "which the macOS Keychain cache cannot quote"
    )
    assert ref not in _rendered(excinfo.value)
    assert keychain.calls == []


def test_cached_malformed_key_rejected_without_leaking(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    keychain.items[(KEYCHAIN_SERVICE, OP_REF)] = "example\x01secret"
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    assert "example\x01secret" not in _rendered(excinfo.value)


def test_missing_security_binary_maps_to_auth_error(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)

    def _missing(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError(2, "No such file or directory", "security")

    monkeypatch.setattr(keys.subprocess, "run", _missing)
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    assert str(excinfo.value) == "macOS security CLI not found on PATH"
    assert OP_REF not in _rendered(excinfo.value)


def test_op_failure_does_not_leak_reference(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)

    def _fail(*_args: object, **_kwargs: object) -> object:
        return types.SimpleNamespace(returncode=1, stdout="", stderr=f"{OP_REF} not found")

    keychain.op = _fail
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    assert OP_REF not in _rendered(excinfo.value)
    assert keychain.items == {}


def test_missing_op_binary_maps_to_auth_error_without_leaking(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)

    def _missing(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError(2, "No such file or directory", "op")

    keychain.op = _missing
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    assert str(excinfo.value) == "1Password CLI (op) not found on PATH"
    assert OP_REF not in str(excinfo.value)
    assert OP_REF not in _rendered(excinfo.value)


@pytest.mark.parametrize(
    "bad_key",
    ["example\ufffdsecret", "example\x01secret"],
    ids=["undecodable-replacement", "control-byte"],
)
def test_malformed_op_output_rejected_without_leaking(
    getaway_home: Path, monkeypatch: pytest.MonkeyPatch, keychain: FakeKeychain, bad_key: str
) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    _write_prefs_ref(OP_REF)
    keychain.op = lambda *_a, **_k: types.SimpleNamespace(
        returncode=0, stdout=bad_key + "\n", stderr=""
    )
    with pytest.raises(AuthError) as excinfo:
        _resolve()
    rendered = _rendered(excinfo.value)
    assert bad_key not in rendered
    assert OP_REF not in rendered
    assert keychain.items == {}


@pytest.mark.parametrize("key", ["example_valid_key-123", "!~"], ids=["typical", "ascii-bounds"])
def test_validate_passes_printable_ascii(key: str) -> None:
    assert keys.validate(key, SERVICE) == key


@pytest.mark.parametrize(
    "bad_key",
    ["bad\r\nkey", "bad key", "bad\x00key"],
    ids=["crlf", "whitespace", "non-printable"],
)
def test_validate_rejects_without_leaking(bad_key: str) -> None:
    with pytest.raises(AuthError) as excinfo:
        keys.validate(bad_key, SERVICE)
    rendered = _rendered(excinfo.value)
    assert bad_key not in str(excinfo.value)
    assert bad_key not in rendered
