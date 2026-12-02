"""An in-memory stand-in for the macOS ``security`` CLI the key cache shells out to."""

import shlex
import types
from collections.abc import Callable

KEYCHAIN_ITEM_NOT_FOUND = 44


def _flag(tokens: list[str], flag: str) -> str:
    return tokens[tokens.index(flag) + 1]


def _forbidden_op(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("op must not run")


class FakeKeychain:
    """The ``security`` CLI over an in-memory login keychain; any other argv goes to ``op``."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[list[str], str | None]] = []
        self.failures: dict[str, int] = {}
        self.op: Callable[..., object] = _forbidden_op

    def run(self, argv: list[str], **kwargs: object) -> object:
        if argv[0] != "security":
            return self.op(argv, **kwargs)
        stdin = kwargs.get("input")
        assert stdin is None or isinstance(stdin, str)
        self.calls.append((argv, stdin))
        tokens = shlex.split(stdin) if argv[1:] == ["-i"] and stdin else argv[1:]
        verb = tokens[0]
        if verb in self.failures:
            return types.SimpleNamespace(returncode=self.failures[verb], stdout="", stderr="")
        item = (_flag(tokens, "-s"), _flag(tokens, "-a"))
        if verb == "add-generic-password":
            self.items[item] = bytes.fromhex(_flag(tokens, "-X")).decode()
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if item not in self.items:
            return types.SimpleNamespace(returncode=KEYCHAIN_ITEM_NOT_FOUND, stdout="", stderr="")
        if verb == "delete-generic-password":
            del self.items[item]
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        assert verb == "find-generic-password"
        return types.SimpleNamespace(returncode=0, stdout=self.items[item] + "\n", stderr="")
