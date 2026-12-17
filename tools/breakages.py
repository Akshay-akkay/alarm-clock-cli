#!/usr/bin/env python3
"""Break the code on purpose, one way at a time, and confirm a test notices.

Passing tests show that the code does what the tests check. This shows the
other half: that the tests would fail if the code were wrong. Each entry below
is one small, deliberate bug. For each one a copy of the project is made, the
bug is put in, and the tests for that file are run. A test must fail.

    python3 tools/breakages.py            run them all
    python3 tools/breakages.py ringer     only entries whose name or file contains "ringer"
    python3 tools/breakages.py --list     show the entries and stop

The project itself is never changed; all the work happens in temporary copies.
It needs the development tools, like the tests do (see README.md).

Each entry ends one of three ways:

    caught   a test failed, as it should
    MISSED   every test still passed, so something is not tested
    STALE    the text this entry replaces is not in the code exactly once any
             more, so the entry needs updating

Keeping the list honest:
- When you change a line named here, the entry goes STALE. Fix it in the same
  commit.
- When you fix a bug that the tests had missed, add that bug here.
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = Path("src") / "alarm_clock"

# A backstop. The per-test timeout in pyproject.toml should always fire first.
RUN_LIMIT = 600  # seconds


@dataclass(frozen=True)
class Breakage:
    name: str
    file: str  # in src/alarm_clock/
    old: str  # must be in the file exactly once
    new: str
    # The test files that must notice. Left empty, it is the test file named
    # after `file`: schedule.py is checked by tests/test_schedule.py.
    tests: tuple[str, ...] = ()

    def test_files(self) -> tuple[str, ...]:
        return self.tests or (f"tests/test_{Path(self.file).stem}.py",)


END_TO_END = ("tests/test_end_to_end.py",)

BREAKAGES = [
    # --- schedule.py: what a time means, and wait / ring / missed -------------
    Breakage(
        "second-of-a-repeated-time",
        "schedule.py",
        "replace(fold=0)",
        "replace(fold=1)",
    ),
    Breakage(
        "exactly-ten-minutes-late-does-not-ring",
        "schedule.py",
        "if late_by <= GRACE:",
        "if late_by < GRACE:",
    ),
    Breakage(
        "the-exact-minute-is-not-counted-as-passed",
        "schedule.py",
        "if candidate > after:",
        "if candidate >= after:",
    ),
    Breakage(
        "12pm-read-as-24",
        "schedule.py",
        'hour = hour % 12 + (12 if suffix == "pm" else 0)',
        'hour = hour + (12 if suffix == "pm" else 0)',
    ),
    Breakage(
        "weekday-search-one-day-short",
        "schedule.py",
        "for offset in range(8):",
        "for offset in range(7):",
    ),
    Breakage(
        "missed-snooze-not-folded-into-the-missed-days",
        "schedule.py",
        "    if snooze.action is not Action.MISSED:\n        return snooze",
        "    if True:\n        return snooze",
    ),
    Breakage(
        "missed-snooze-dropped-from-the-count",
        "schedule.py",
        "return replace(regular, missed=(*snooze.missed, *regular.missed))",
        "return regular",
    ),
    # --- store.py: the file, the locks, the Alarm record ---------------------
    Breakage(
        "no-lock-when-writing",
        "store.py",
        "fcntl.flock(lock, fcntl.LOCK_EX)  # waits",
        "pass  # waits",
    ),
    Breakage(
        "save-over-the-file-in-place",
        "store.py",
        'temporary = self.path.with_name(self.path.name + ".tmp")',
        "temporary = self.path",
    ),
    Breakage(
        "unreadable-file-treated-as-empty",
        "store.py",
        '        raise StoreError(\n            f"Can\'t read the alarm file',
        "        return Contents()\n"
        '        raise StoreError(\n            f"Can\'t read the alarm file',
    ),
    Breakage(
        "second-watcher-allowed",
        "store.py",
        "fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)",
        "pass",
    ),
    Breakage(
        "watcher-gives-up-on-the-lock-at-once",
        "store.py",
        "give_up_at = monotonic() + WATCHER_START_WAIT",
        "give_up_at = monotonic()",
    ),
    Breakage(
        "id-reused-after-a-remove",
        "store.py",
        "next_id=max([next_id, *(used + 1 for used in ids)])",
        "next_id=max([1, *(used + 1 for used in ids)])",
    ),
    Breakage(
        "date-at-the-edge-of-the-calendar-is-a-traceback",
        "store.py",
        "except (ValueError, TypeError, OverflowError) as error:",
        "except (ValueError, TypeError) as error:",
    ),
    Breakage(
        "any-year-accepted-from-the-file",
        "store.py",
        "    if moment.year not in _YEARS:",
        "    if False:",
    ),
    Breakage(
        "removed-alarm-written-back",
        "store.py",
        "            contents.alarms[:] = [\n"
        "                changed\n"
        "                for alarm in contents.alarms\n"
        "                if (changed := changes.get(alarm.id, alarm)) is not None\n"
        "            ]",
        "            kept = [a for a in contents.alarms if a.id not in changes]\n"
        "            contents.alarms[:] = kept + [a for a in changes.values() if a is not None]",
    ),
    Breakage(
        "snooze-ignored-when-checking-a-one-off",
        "store.py",
        "due = self.at if self.snoozed_until is None else self.snoozed_until",
        "due = self.at",
    ),
    Breakage(
        "finished-one-off-keeps-its-original-time",
        "store.py",
        "return replace(self, at=as_utc(due), snoozed_until=None, outcome=outcome)",
        "return replace(self, snoozed_until=None, outcome=outcome)",
    ),
    # --- cli.py: add, list, remove -------------------------------------------
    Breakage(
        "list-not-sorted",
        "cli.py",
        "rows.sort(key=lambda row: row[:2])",
        "pass",
    ),
    Breakage(
        "delay-allowed-with-daily",
        "cli.py",
        "        if days is not None:\n            raise UsageError(",
        "        if False:\n            raise UsageError(",
    ),
    Breakage(
        "label-stored-without-cleaning",
        "cli.py",
        "    label = _clean_label(args.label)\n",
        "    label = args.label\n",
    ),
    Breakage(
        "list-hides-earlier-missed-days",
        "cli.py",
        'earlier = f", missed {len(verdict.missed)}" if verdict.missed else ""',
        'earlier = ""',
    ),
    Breakage(
        "unknown-time-zone-not-mentioned",
        "cli.py",
        "        if not system_clock.knows_clock_changes(tz):",
        "        if False:",
    ),
    # --- watcher.py: the run loop --------------------------------------------
    Breakage(
        "recorded-before-ringing",
        "watcher.py",
        "        answer = self._ringer.ring(",
        "        self._store.apply(\n"
        "            {a.id: a.resolved(v.due, Outcome.DISMISSED) for a, v in ringing}\n"
        "        )\n"
        "        answer = self._ringer.ring(",
    ),
    Breakage(
        "snooze-not-stored",
        "watcher.py",
        "changes = {alarm.id: alarm.snoozed(verdict.due, until) for alarm, verdict in ringing}",
        "changes = {}",
    ),
    Breakage(
        "miss-not-recorded",
        "watcher.py",
        "changes[alarm.id] = alarm.resolved(verdict.due, Outcome.MISSED)",
        "pass",
    ),
    Breakage(
        "unanswered-treated-as-dismissed",
        "watcher.py",
        "        Outcome.UNANSWERED,\n",
        "        Outcome.DISMISSED,\n",
    ),
    Breakage(
        "finished-alarms-checked-again",
        "watcher.py",
        "for alarm in alarms if not alarm.finished]",
        "for alarm in alarms]",
    ),
    Breakage(
        "lateness-not-said",
        "watcher.py",
        "if verdict.late_by > ON_TIME:",
        "if False:",
    ),
    Breakage(
        "todays-ring-called-snoozed",
        "watcher.py",
        "        if verdict.due == alarm.snoozed_until:",
        "        if alarm.snoozed_until is not None:",
    ),
    Breakage(
        "snooze-applies-to-the-first-alarm-only",
        "watcher.py",
        "alarm.snoozed(verdict.due, until) for alarm, verdict in ringing}",
        "alarm.snoozed(verdict.due, until) for alarm, verdict in ringing[:1]}",
    ),
    Breakage(
        # Dismissed and unanswered rings are recorded by the same line.
        "the-end-of-a-ring-applies-to-the-first-alarm-only",
        "watcher.py",
        "alarm.resolved(verdict.due, outcome) for alarm, verdict in ringing}",
        "alarm.resolved(verdict.due, outcome) for alarm, verdict in ringing[:1]}",
    ),
    Breakage(
        "ring-not-recorded",
        "watcher.py",
        "        self._store.apply(changes)\n        self._say(result)",
        "        self._say(result)",
        tests=END_TO_END,
    ),
    Breakage(
        "miss-never-reported",
        "watcher.py",
        "        self._report_missed(checked, now, tz)\n",
        "",
        tests=END_TO_END,
    ),
    # --- ringer.py: the sound and the answer ---------------------------------
    Breakage(
        "stray-enter-not-discarded",
        "ringer.py",
        "termios.tcflush(keyboard, termios.TCIFLUSH)",
        "pass",
    ),
    Breakage(
        "sound-not-stopped",
        "ringer.py",
        "            sound.stop()\n            self._bell_only",
        "            self._bell_only",
    ),
    Breakage(
        "no-bell-when-the-sound-fails",
        "ringer.py",
        "                self.bell_only = True\n",
        "                pass\n",
    ),
    Breakage(
        "closed-stdin-asked-again-and-again",
        "ringer.py",
        "                listening = False",
        "                pass",
    ),
    Breakage(
        "ctrl-d-ends-the-keyboard",
        "ringer.py",
        "            elif _is_terminal(keyboard):",
        "            elif False:",
    ),
    Breakage(
        "time-asleep-not-counted",
        "ringer.py",
        "            (self._wall_end - self._now()).total_seconds(),",
        '            float("inf"),',
    ),
    Breakage(
        "clock-set-back-extends-the-ring",
        "ringer.py",
        "            self._steady_end - monotonic(),",
        '            float("inf"),',
    ),
    Breakage(
        "looks-at-the-clock-too-rarely",
        "ringer.py",
        "LOOK = 1.0  # seconds",
        "LOOK = 8.0  # seconds",
    ),
    Breakage(
        "mistyped-line-restarts-the-time-limit",
        "ringer.py",
        "            # Anything else is more likely a slip than a decision. Keep ringing.\n"
        "            print(PROMPT, file=out, flush=True)\n",
        "            # Anything else is more likely a slip than a decision. Keep ringing.\n"
        "            print(PROMPT, file=out, flush=True)\n"
        "            limit = _Limit(self.timeout, self._now)\n",
    ),
]


def copy_of_project(into: Path) -> None:
    for folder in ("src", "tests"):
        shutil.copytree(
            ROOT / folder,
            into / folder,
            ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
        )
    shutil.copy(ROOT / "pyproject.toml", into)


def run_tests(folder: Path, tests: tuple[str, ...]) -> tuple[bool, str]:
    """Run `tests` in the copy at `folder`. Returns (all passed, what pytest said)."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests],
            cwd=folder,
            capture_output=True,
            text=True,
            timeout=RUN_LIMIT,
        )
    except subprocess.TimeoutExpired:
        return False, f"HUNG: still running after {RUN_LIMIT} seconds"
    return result.returncode == 0, result.stdout + result.stderr


def unbroken_tests_pass(tests: tuple[str, ...]) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory(prefix="alarm-unbroken-") as folder:
        copy_of_project(Path(folder))
        return run_tests(Path(folder), tests)


def try_breakage(breakage: Breakage) -> tuple[str, str]:
    """Returns (caught / MISSED / STALE, a detail to show beside it)."""
    with tempfile.TemporaryDirectory(prefix="alarm-broken-") as folder:
        copy = Path(folder)
        copy_of_project(copy)
        target = copy / SOURCE / breakage.file
        text = target.read_text()
        found = text.count(breakage.old)
        if found != 1:
            return "STALE", f"the text to replace is in {breakage.file} {found} times, not once"
        target.write_text(text.replace(breakage.old, breakage.new))

        passed, said = run_tests(copy, breakage.test_files())
        if passed:
            return "MISSED", f"{', '.join(breakage.test_files())} still passed"
        if said.startswith("HUNG"):
            return "MISSED", said
        failed = first_failed_test(said)
        return "caught", f"by {failed}" if failed else "the test run failed"


def first_failed_test(said: str) -> str | None:
    """The name of the first test pytest reported as failed, if it named one.

    Reads lines such as "FAILED tests/test_store.py::test_name - AssertionError".
    """
    for line in said.splitlines():
        if line.startswith(("FAILED", "ERROR")) and "::" in line:
            return line.split("::", 1)[1].split(" ")[0]
    return None


def matching(only: list[str]) -> list[Breakage]:
    """The entries whose name or file contains one of the words. All of them
    when no word is given."""
    if not only:
        return list(BREAKAGES)
    return [
        breakage
        for breakage in BREAKAGES
        if any(word in breakage.name or word in breakage.file for word in only)
    ]


def report(chosen: list[Breakage], results: list[tuple[str, str]]) -> int:
    """Print one line per entry and the totals. Returns the exit code."""
    width = max(len(breakage.name) for breakage in chosen)
    for breakage, (verdict, detail) in zip(chosen, results):
        print(f"{verdict:<7} {breakage.name:<{width}}  {detail}")
    verdicts = [verdict for verdict, _ in results]
    caught = verdicts.count("caught")
    print(f"\n{caught} of {len(chosen)} breakages caught.")
    for word in ("MISSED", "STALE"):
        if word in verdicts:
            print(f"{verdicts.count(word)} {word}.")
    return 0 if caught == len(chosen) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("only", nargs="*", help="run entries whose name or file contains this")
    parser.add_argument("--list", action="store_true", help="show the entries and stop")
    parser.add_argument("--jobs", type=int, default=4, help="how many to run at once (default 4)")
    args = parser.parse_args()

    names = [breakage.name for breakage in BREAKAGES]
    assert len(set(names)) == len(names), "two entries share a name"
    chosen = matching(args.only)
    if args.list:
        for breakage in chosen:
            print(f"{breakage.file:<12} {breakage.name}")
        print(f"{len(chosen)} breakages")
        return 0
    if not chosen:
        print("No entry matches.")
        return 2

    # First make sure the unbroken code passes. If it does not, every entry
    # would look "caught" and the result would mean nothing.
    test_sets = sorted({breakage.test_files() for breakage in chosen})
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for tests, (passed, said) in zip(test_sets, pool.map(unbroken_tests_pass, test_sets)):
            if not passed:
                print(f"The unbroken code fails {', '.join(tests)}. Fix that first.\n")
                print("\n".join(said.splitlines()[-15:]))
                return 2

        results = list(pool.map(try_breakage, chosen))

    return report(chosen, results)


if __name__ == "__main__":
    sys.exit(main())
