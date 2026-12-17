# alarm

A terminal alarm clock for macOS, for someone who works in a terminal all day: "standup at 10:00", "tea in 10 minutes".

It makes one promise:

> If I set an alarm, it goes off once at the right time, or I am clearly told it was missed.

The reasoning behind what was built, what was left out, and each trade-off is in [DESIGN.md](DESIGN.md), which was written before any code.

## Requirements

- macOS
- Python 3.11 or newer
- Nothing else. It uses only the standard library, and plays a built-in macOS sound with the built-in `afplay`.

## Try it

You need two terminal tabs: one runs the watcher, the other is where you type commands.

Without installing anything, from this folder:

```
# tab 1: the watcher. Leave it open.
PYTHONPATH=src python3 -m alarm_clock run

# tab 2
PYTHONPATH=src python3 -m alarm_clock add 10s --label "Tea"
```

Ten seconds later tab 1 rings. Press Enter there to dismiss it.

If `python3` is older than 3.11, which the one that ships with macOS is, you get one line saying so. Use `python3.11` or newer instead.

To get a plain `alarm` command, install it:

```
python3 -m venv .venv && source .venv/bin/activate
pip install .
alarm run
```

The rest of this page writes `alarm` for short.

## Commands

```
alarm add WHEN [--label TEXT] [--daily | --days mon,wed,fri]
alarm list
alarm remove ID
alarm run
```

`WHEN` is a clock time (`07:30`, `7:30pm`) or a delay (`10m`, `1h30m`, `45s`).

```
$ alarm add 07:30 --label Standup
Added alarm 1 (Standup). Rings Fri 18 Dec 07:30 (in 9h 15m).

$ alarm add 10m --label Tea
Added alarm 2 (Tea). Rings Thu 17 Dec 22:24 (in 10m).

$ alarm add 9:00am --days mon,wed,fri --label Review
Added alarm 3 (Review). Rings Fri 18 Dec 09:00 (in 10h 45m), then every mon, wed, fri.

$ alarm list
ID  WHEN                           REPEATS      LABEL
2   Thu 17 Dec 22:24 (in 9m 59s)   once         Tea
1   Fri 18 Dec 07:30 (in 9h 15m)   once         Standup
3   Fri 18 Dec 09:00 (in 10h 45m)  mon,wed,fri  Review

$ alarm remove 2
Removed alarm 2 (Tea).
```

And the watcher, in its own tab:

```
$ alarm run
Watching 1 alarm. Leave this open; press Ctrl+C to stop.
Next: alarm 1 (Tea), Thu 17 Dec 22:49 (in 2s).
ALARM 22:49: alarm 1 (Tea)
Press Enter to dismiss, or s then Enter to snooze.
Dismissed.
Picked up alarm 2 (Call). Rings Thu 17 Dec 22:49 (in 1s).
ALARM 22:49: alarm 2 (Call)
Press Enter to dismiss, or s then Enter to snooze.
Snoozed until 22:54.
```

## How it behaves

**Alarms ring only while `alarm run` is open.** This is the main trade-off (DESIGN.md, D1). Because of it, `add` and `list` tell you when no watcher is running, and the watcher tells you what was missed when it starts.

**What a time means.**
- `07:30` is the next 07:30. If that has passed today, it is tomorrow.
- A delay such as `10m` always rings once. It cannot be combined with `--daily` or `--days`.
- Every `add` prints the exact moment it will ring, so a misread time shows up at once.

**Late and missed alarms.** If the laptop was asleep or the watcher was closed when an alarm was due:
- up to 10 minutes late, it rings and says how late it is;
- later than that, it does not ring and is reported as missed;
- a repeating alarm that missed several days gives one line, not one ring per day.

A missed or unanswered one-off stays in `alarm list`, marked as such, until you remove it.

**Ringing.**
- Enter dismisses. `s` then Enter snoozes for 5 minutes. A snooze is saved and survives a restart.
- With no answer it stops after 2 minutes and is marked unanswered.
- Alarms due at the same moment ring together, and one answer covers all of them.
- Anything typed in the watcher's tab before a ring is thrown away when the ring starts, so a stray Enter cannot silently dismiss the next alarm.
- If the sound cannot be played, the terminal bell is used instead and the watcher says so.

**Repeating alarms follow the local clock.** 07:30 stays 07:30 after a clock change or a flight. On the night clocks go forward, a time that does not exist rings at the shifted time (02:30 becomes 03:30). On the night they go back, a time that happens twice rings the first time only. A one-off alarm is a fixed instant and does not move.

**If the watcher dies while ringing**, nothing was recorded, so the next watcher rings that alarm again or reports it as missed. An alarm can ring twice this way. It is never lost in silence (DESIGN.md, D6).

**Where things are kept.** Alarms are one JSON file, `~/Library/Application Support/alarm-clock/alarms.json`. If that file cannot be read, every command stops with the reason and leaves the file untouched.

| Variable | Effect |
|---|---|
| `ALARM_CLOCK_HOME` | Keep the alarms in this folder instead. |
| `ALARM_CLOCK_SOUND=off` | `alarm run` shows alarms without making a sound. |

## Testing

```
python3 -m pip install --group dev
./check
```

`./check` is the one command that must pass: it lints, then runs the tests. CI runs the same file on macOS with Python 3.11 and 3.14 (`.github/workflows/check.yml`).

334 tests, about 35 seconds. No test is allowed to run for more than a minute, so a hung test fails instead of holding up the run.

### Tested automatically

| What | How |
|---|---|
| Time rules: parsing, "already passed means tomorrow", midnight, weekdays, clock changes, late, missed | A clock passed in by the test. No waiting, no patching. Clock changes use `Europe/London`. |
| Storage: two commands at once, a crash during a save, an unreadable file, a second watcher | Real files, real locks and real separate processes, including six processes adding at once and a watcher killed with no warning. |
| The watcher: snooze, several alarms at once, Ctrl+C during a ring, an alarm removed while ringing, a change of time zone | The real watcher with a clock the test moves by hand. |
| Ringing: Enter, snooze, the time limit, a closed stdin, Ctrl+D, a stray Enter, the sound stopping, the bell fallback | A pipe or a pseudo-terminal as the keyboard, and small shell commands as the sound player. No test makes a real sound. |
| The whole program | `tests/test_end_to_end.py` starts the real program as separate processes with the real clock: an alarm added from a second process rings on time, once and only once. |

The tests themselves were checked. After each step the code was broken on purpose, 43 different ways in all, to confirm that a test failed each time. Where one did not, or where the test run hung instead of failing, a test was added or fixed. Those 43 breakages are kept in `tools/breakages.py`, which puts each one into a copy of the project and reports any that the tests miss:

```
python3 tools/breakages.py
```

### Tested by hand

Two things cannot be tested automatically and matter most. Both were done by hand:

| Check | How | Result |
|---|---|---|
| The sound is audible and loops until answered | `alarm run` in one tab, then an alarm a few seconds away from another | Passed. The sound was audible and looped until Enter was pressed. |
| Sleeping past an alarm by less than 10 minutes | Add an alarm, close the lid for 5 minutes, open it | Passed. It rang and said how late it was. |
| Sleeping past an alarm by more than 10 minutes | Add an alarm, close the lid for 15 minutes, open it | Passed. It reported a miss and did not ring. |

### Not tested

- Closing the lid while an alarm is already ringing. The code that ends that ring is tested by moving a fake clock, not by sleeping the laptop.
- A real clock change on a real machine. It is simulated with a time zone that has one.
- Anything other than macOS.
- A sound player that hangs without failing. Only a player that fails or is missing is covered.

## Known limits

- No alarm rings while the laptop is asleep or the watcher is closed. They are reported afterwards.
- Lateness of 5 seconds or less is not mentioned. The watcher looks at the clock once a second, so every alarm is a fraction of a second late.
- A one-off that was snoozed and then missed or left unanswered is listed at its snooze time. Its original time is not kept.
- There is no edit or pause. Remove the alarm and add it again.

## How the code is laid out

```
src/alarm_clock/
  schedule.py      parsing times, next due time, the late/missed decision. Pure: no file, clock or sound.
  system_clock.py  the only module that reads the real time and time zone
  store.py         the Alarm record, the JSON file, locking, all-or-nothing saves
  ringer.py        the sound, the terminal bell fallback, reading the answer
  watcher.py       the `alarm run` loop
  cli.py           arguments and output
```

`schedule.py` is handed the current time and time zone as arguments. That one decision is what lets midnight, weekday and clock-change cases be tested in milliseconds.

## What comes next

- A `launchd` agent, so alarms ring without an open terminal.
- A scheduler library for repeating alarms, to take over the edge cases this code handles itself (DESIGN.md, D2).
- Linux support, with a real test run.
