"""Ringing: the sound, the terminal bell fallback, and reading the answer.

The ringer knows nothing about alarms. It is given lines to show, makes a
noise until someone answers or it gives up, and reports which happened.
"""

import os
import select
import subprocess
import sys
import termios
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from enum import Enum
from time import monotonic, sleep
from typing import TextIO

from alarm_clock import system_clock

# A built-in macOS sound, played with the built-in player. No dependencies.
AFPLAY = ("afplay", "/System/Library/Sounds/Glass.aiff")

# After this long with no answer, the ring stops by itself.
RING_TIMEOUT = 120.0  # seconds

# The pause between one play of the sound and the next.
GAP = 0.3  # seconds

# A waiting ring looks at the clocks again at least this often. See _Limit.
LOOK = 1.0  # seconds

# How long to wait after Ctrl+D before listening again. See Ringer._read_line.
CTRL_D_PAUSE = 0.05  # seconds

PROMPT = "Press Enter to dismiss, or s then Enter to snooze."

NO_KEYBOARD = (
    "Can't read the keyboard here, so this alarm can't be answered. "
    "It will stop by itself."
)


class Answer(Enum):
    DISMISSED = "dismissed"
    SNOOZED = "snoozed"
    UNANSWERED = "unanswered"


class Ringer:
    def __init__(
        self,
        *,
        command: Sequence[str] | None = AFPLAY,
        timeout: float = RING_TIMEOUT,
        stdin: TextIO | None = None,
        out: TextIO | None = None,
        now: Callable[[], datetime] = system_clock.now,
    ) -> None:
        """`command` plays the sound once; None means no sound at all.
        `stdin` and `out` default to the real ones at the time of each ring."""
        self.command = command
        self.timeout = timeout
        self._stdin = stdin
        self._out = out
        self._now = now
        self._typed = b""  # read from the keyboard but not yet used
        self._bell_only = False  # set once the sound has failed

    def ring(self, lines: Sequence[str]) -> Answer:
        """Show `lines`, make a noise, and wait for an answer.

        Always stops the noise before returning, including when Ctrl+C
        interrupts it.
        """
        out = self._out if self._out is not None else sys.stdout
        for line in lines:
            print(line, file=out)
        print(PROMPT, file=out, flush=True)

        keyboard = self._keyboard()
        self._discard_typed_ahead(keyboard)
        sound = _Sound(self.command, out, self._bell_only)
        sound.start()
        try:
            return self._wait_for_answer(keyboard, out)
        finally:
            sound.stop()
            self._bell_only = sound.bell_only

    # --- the answer --------------------------------------------------------

    def _keyboard(self) -> int | None:
        stdin = self._stdin if self._stdin is not None else sys.stdin
        try:
            return stdin.fileno()
        except (AttributeError, OSError, ValueError):
            return None  # no stdin, or it is closed

    def _discard_typed_ahead(self, keyboard: int | None) -> None:
        """Throw away anything typed before the ring started.

        The watcher sits in a terminal for hours. An Enter pressed in that tab
        by accident would otherwise wait in the terminal's buffer and dismiss
        the next alarm the instant it rang, before anyone heard it.

        Only for a real terminal. Input from a pipe was written on purpose.
        """
        if not _is_terminal(keyboard):
            return
        try:
            termios.tcflush(keyboard, termios.TCIFLUSH)
        except termios.error:
            return
        self._typed = b""

    def _wait_for_answer(self, keyboard: int | None, out: TextIO) -> Answer:
        # One limit for the whole ring. A mistyped line does not restart it.
        limit = _Limit(self.timeout, self._now)
        while True:
            line = self._read_line(keyboard, limit, out)
            if line is None:
                return Answer.UNANSWERED
            word = line.strip().lower()
            if word == "":
                return Answer.DISMISSED
            if word in ("s", "snooze"):
                return Answer.SNOOZED
            # Anything else is more likely a slip than a decision. Keep ringing.
            print(PROMPT, file=out, flush=True)

    def _read_line(self, keyboard: int | None, limit: "_Limit", out: TextIO) -> str | None:
        """The next line typed, or None when time runs out."""
        listening = True
        while b"\n" not in self._typed:
            remaining = limit.remaining()
            if remaining <= 0:
                return None
            if not listening:
                sleep(min(remaining, LOOK))
                continue
            data = self._read_some(keyboard, min(remaining, LOOK))
            if data is None:
                continue  # nothing typed yet; look at the clocks again
            if data:
                self._typed += data
            elif _is_terminal(keyboard):
                # Ctrl+D. On a terminal it reads as "nothing", once, and the
                # keyboard still works afterwards, so carry on listening. The
                # short pause stops this spinning if the terminal has in fact
                # gone away and every read comes back empty.
                sleep(CTRL_D_PAUSE)
            else:
                # A closed stdin, or one that is not a keyboard. Asking it
                # again would answer "nothing" at once, forever. Ring out the
                # time instead.
                print(NO_KEYBOARD, file=out, flush=True)
                listening = False
        line, _, self._typed = self._typed.partition(b"\n")
        return line.decode("utf-8", errors="replace")

    @staticmethod
    def _read_some(keyboard: int | None, wait: float) -> bytes | None:
        """What was typed within `wait` seconds. None if nothing was; empty
        bytes if the keyboard gave an end of input or cannot be read."""
        if keyboard is None:
            return b""
        try:
            ready, _, _ = select.select([keyboard], [], [], wait)
            return os.read(keyboard, 4096) if ready else None
        except (OSError, ValueError):
            return b""


def _is_terminal(keyboard: int | None) -> bool:
    return keyboard is not None and os.isatty(keyboard)


class _Limit:
    """How long a ring may last, kept on two clocks at once.

    The steady clock counts time awake and cannot be set, so it is the one to
    trust while the laptop is running. But it stops while the laptop sleeps:
    with it alone, a ring cut short by closing the lid would pick up where it
    left off when the lid opened, hours later. The wall clock does count time
    asleep, but it can be set back. So the ring ends as soon as either clock
    says the time is up.

    Waiting is done in short steps (LOOK), because a wait that started before
    the laptop slept does not notice the time asleep either.
    """

    def __init__(self, seconds: float, now: Callable[[], datetime]) -> None:
        self._now = now
        self._steady_end = monotonic() + seconds
        self._wall_end = now() + timedelta(seconds=seconds)

    def remaining(self) -> float:
        return min(
            self._steady_end - monotonic(),
            (self._wall_end - self._now()).total_seconds(),
        )


class _Sound:
    """Plays the sound over and over on a background thread until stopped.

    If the sound cannot be played, it says so once and switches to the
    terminal bell, so a broken player never means a silent alarm.
    """

    def __init__(self, command: Sequence[str] | None, out: TextIO, bell_only: bool) -> None:
        self._command = command
        self._out = out
        self.bell_only = bell_only
        self._stopped = threading.Event()
        self._lock = threading.Lock()  # guards starting and stopping a player
        self._process: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._command is None:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                self._process.terminate()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        while not self._stopped.is_set():
            if self.bell_only:
                self._out.write("\a")
                self._out.flush()
                self._stopped.wait(1.0)
            elif self._play_once():
                self._stopped.wait(GAP)
            elif not self._stopped.is_set():
                self.bell_only = True
                print(
                    "Couldn't play the alarm sound, so the terminal bell is used instead.",
                    file=self._out,
                    flush=True,
                )

    def _play_once(self) -> bool:
        """True if the sound played to the end."""
        with self._lock:
            # Checked under the lock, so stop() can never miss a player that
            # was started a moment after it looked.
            if self._stopped.is_set():
                return False
            try:
                self._process = subprocess.Popen(
                    list(self._command),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                return False
        return self._process.wait() == 0
