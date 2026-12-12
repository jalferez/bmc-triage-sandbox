"""Shared bits for the mock CLI tools."""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from triagelab.console.transcripts import BMC_HOSTNAME, HOST_HOSTNAME
from triagelab.core.runtime import Session, session
from triagelab.core.store import Store

# exit code a tool uses to tell its shim "the machine went away, close the shell"
DISCONNECT = 75


class Disconnected(Exception):
    def __init__(self, hostname: str) -> None:
        super().__init__(hostname)
        self.hostname = hostname


class Usage(Exception):
    """Bad arguments. The message is printed to stderr."""


@dataclass
class Env:
    ctx: str  # "bmc" or "host"
    store: Store
    argv: list[str]

    @property
    def hostname(self) -> str:
        return BMC_HOSTNAME if self.ctx == "bmc" else HOST_HOSTNAME

    @contextmanager
    def session(self) -> Iterator[Session]:
        dropped: Disconnected | None = None
        with session(self.store, self.ctx, shlex.join(self.argv)) as s:
            if self.ctx == "bmc" and not s.view.bmc_up:
                raise Disconnected(BMC_HOSTNAME)
            if self.ctx == "host" and not s.view.host_up:
                raise Disconnected(HOST_HOSTNAME)
            try:
                yield s
            except Disconnected as e:
                # the command itself took the machine down: save first, then hang up
                dropped = e
        if dropped:
            raise dropped


def confirm(question: str) -> bool:
    try:
        answer = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return False
    return answer in ("", "y", "yes")


def int_arg(text: str, what: str) -> int:
    try:
        return int(text, 0)
    except ValueError:
        raise Usage(f"Error: {what} invalid!") from None
