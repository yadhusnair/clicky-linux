"""Turning a stream of text into speakable lines.

Clicky starts talking before the model has finished thinking. That only sounds
natural if it speaks in whole sentences, so this buffers characters and releases
a line the moment one is complete. Very long clauses are released on a comma so
a rambling answer does not sit silent.
"""

from __future__ import annotations

import re

from .protocol import spoken_form

SENTENCE_END = re.compile(r"[.!?…]['\")\]]*\s")
SOFT_BREAK = re.compile(r"[,;:]\s")
MIN_CHARS = 14
SOFT_BREAK_AFTER = 140


class SentenceSpeaker:
    """Feeds finished sentences to a text-to-speech engine, in order."""

    def __init__(self, tts, enabled: bool = True):
        self.tts = tts
        self.enabled = enabled
        self._buffer = ""
        self.spoke_anything = False

    def feed(self, text: str) -> None:
        if not self.enabled or not text:
            return
        self._buffer += text
        while True:
            cut = self._next_cut()
            if cut is None:
                return
            line, self._buffer = self._buffer[:cut], self._buffer[cut:]
            self._say(line)

    def flush(self) -> None:
        line, self._buffer = self._buffer, ""
        self._say(line)

    def drop(self) -> str:
        """Give back whatever has not been spoken, without speaking it."""
        line, self._buffer = self._buffer, ""
        return line

    # ------------------------------------------------------------------ helpers

    def _next_cut(self) -> int | None:
        match = SENTENCE_END.search(self._buffer)
        if match and match.end() >= MIN_CHARS:
            return match.end()
        if len(self._buffer) > SOFT_BREAK_AFTER:
            soft = SOFT_BREAK.search(self._buffer, MIN_CHARS)
            if soft:
                return soft.end()
        return None

    def _say(self, line: str) -> None:
        line = spoken_form(line)
        if not self.enabled or len(line.strip()) < 2:
            return
        self.tts.enqueue(line)
        self.spoke_anything = True
