"""Backend interface shared by the CLI engines that power Clicky."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Callable, Iterable

EventSink = Callable[[dict], None]


@dataclass
class Reply:
    text: str
    ok: bool = True
    error: str = ""
    cost_usd: float = 0.0
    session_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


class Backend:
    """A conversational engine that keeps context between turns."""

    name = "base"
    env: dict | None = None

    def set_env(self, env: dict | None) -> None:
        """Environment for the engine process, used to put Clicky's desktop
        tools on the agent's PATH."""
        self.env = env

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def reset(self) -> None:
        """Throw away the conversation and begin a fresh one."""

    def interrupt(self) -> None:
        """Abort the turn in flight, if the engine supports it."""

    def ask(
        self,
        text: str,
        images: Iterable[str] = (),
        mode: str = "talk",
        on_event: EventSink | None = None,
    ) -> Reply:
        raise NotImplementedError

    @property
    def busy(self) -> bool:
        return False


def which(binary: str) -> str | None:
    return shutil.which(binary)


def available_engines() -> list[str]:
    return [name for name in ("claude", "agy") if which(name)]
