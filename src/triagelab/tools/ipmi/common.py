"""Helpers shared by the ipmitool subcommands."""

from __future__ import annotations

from triagelab.core.runtime import Session
from triagelab.tools.common import Env, Usage

PRIVS = {1: "CALLBACK", 2: "USER", 3: "OPERATOR", 4: "ADMINISTRATOR", 15: "NO ACCESS"}
PRIV_NUM = {v: k for k, v in PRIVS.items()}


class Cmd:
    """What every subcommand handler gets."""

    def __init__(self, env: Env, s: Session, args: list[str]) -> None:
        self.env, self.s, self.args = env, s, args
        self.view = s.view
        self.node = s.node

    def arg(self, i: int, default: str = "") -> str:
        return self.args[i] if len(self.args) > i else default


def need(cond: bool, msg: str) -> None:
    if not cond:
        raise Usage(msg)


def parse_num(text: str, what: str = "value") -> int:
    try:
        return int(text, 0)
    except ValueError:
        try:
            return int(text, 16)
        except ValueError:
            raise Usage(f"Invalid {what}: {text}") from None


def bool_text(v: bool) -> str:
    return "true" if v else "false"
