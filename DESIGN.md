# Alarm clock CLI: design

Written before any code. Brief: "Build an alarm clock as a Python CLI. CLI only, no web UI, no database. No detailed spec; decide what to build with the time you have."

Timebox: 60 minutes (15 planning, 25 build and review, 15 validation, 5 wrap-up). If we run over, features are cut, not validation.

## 1. Problem

"Alarm clock" is ambiguous. We chose one reading: **a reminder tool for someone who works in a terminal all day** ("standup at 10:00", "tea in 10 minutes").

We did not choose a wake-up alarm, because a laptop that is asleep cannot ring and we would be promising something we cannot deliver. We did not choose a plain timer, because it avoids the hard part of the problem, which is wall-clock time.

**Core promise:** if I set an alarm, it goes off once at the right time, or I am clearly told it was missed.

Everything below is judged against that sentence.

## 2. Requirements

1. Add an alarm for a clock time (`07:30`, `7:30am`) or a delay (`10m`, `1h30m`), with an optional label.
2. Alarms are one-off, daily, or on chosen weekdays.
3. List and remove alarms.
4. A watcher (`alarm run`) rings alarms when they are due: a looping sound and the label in the terminal.
5. Dismiss a ringing alarm, or snooze it for 5 minutes.
6. An alarm that could not ring on time is either rung late and labelled as late, or reported as missed. It is never dropped silently.
7. Alarms survive restarts of the watcher and of the machine.

## 3. Non-goals

- Ringing while the laptop is asleep or the watcher is closed. We report these instead (requirement 6).
- A background service (`launchd`). See decision D1.
- Linux and Windows. macOS only, tested on macOS only.
- Natural-language times ("tomorrow at noon"), monthly schedules, cron syntax, end dates.
- Editing or pausing an alarm. Remove it and add it again.
- Desktop notifications, custom sounds, configuration files.

## 4. Decisions

Each decision lists what we rejected and why.

### D1. Alarms run in a foreground watcher

`add`, `list` and `remove` are short commands. `alarm run` is a watcher you leave open in a terminal tab.

- Rejected: one blocking command per alarm (`alarm 07:00` waits, then rings). Simplest, but one alarm per terminal and nothing to list.
- Rejected: a `launchd` background job. It survives closing the terminal, but it installs something on the reviewer's machine, is hard to test in the time we have, and has no terminal to dismiss the alarm from.
- Cost we accept: alarms only ring while the watcher is open. So `add` warns when no watcher is running, and the watcher reports what was missed when it starts.

### D2. One-off, daily and weekday alarms, with our own scheduling code

Ideally a production tool would use a scheduler library such as `APScheduler` for repeating alarms. It already handles late runs and merging several missed runs into one, which reduces the edge cases we have to get right ourselves.

We did not use one here, for two reasons: the tool stays standard-library only (D7), and the scheduling logic is the part of this exercise worth showing. A library would also not remove every edge case: it cannot ring while the process is not running, and daylight-saving behaviour still has to be decided by us.

### D3. What a time means

- `07:30` means the next 07:30. If it has already passed today, it means tomorrow.
- `10m` is always a one-off. Combining it with `--daily` or `--days` is an error.
- Every `add` prints the result, for example `Rings Fri 18 Dec 07:30 (in 9h 42m)`, so a misread time is visible at once.
- A **one-off** is fixed to an exact instant when it is created. Changing time zone does not move it.
- A **repeating** alarm follows local wall-clock time: 07:30 stays 07:30 after a clock change or a flight.
- Daylight saving, repeating alarms: if the time does not exist that day (02:30 on a spring-forward night) it rings at the shifted time (03:30). If the time happens twice, it rings the first time only.

### D4. Late and missed alarms

When the watcher finds an alarm whose time has passed (laptop was asleep, watcher was closed):

- Up to **10 minutes** late: it rings, and says how late it is.
- More than 10 minutes late: it does not ring. It is reported as missed.
- A repeating alarm that missed several days gives one summary line, not one ring per day, and is then scheduled for its next time.

10 minutes is a constant in the code, not a setting. Rejected: always ring late (a 09:00 standup alarm at 14:00 is noise), and never ring late (a 30-second sleep would lose an alarm).

The watcher compares the wall clock to each alarm's due time once a second. It does not sleep until the due time, because a long sleep does not advance while the laptop is asleep, and it would not notice alarms added from another terminal.

### D5. Storage: one JSON file

`add` and `run` are separate processes, so alarms live in `~/Library/Application Support/alarm-clock/alarms.json`.

- A file lock is held for every read-change-write, so two commands cannot overwrite each other.
- Each save writes a temporary file and renames it over the old one, so a crash cannot leave a half-written file.
- A corrupt file stops the command with a clear error. We never overwrite or delete it.
- The watcher holds a second lock for as long as it runs. A second `alarm run` is refused, so nothing rings twice. `add` uses the same lock to detect that no watcher is running.

Rejected: **SQLite**. It is the better tool on merit: transactions would replace both the hand-written lock and the temp-file rename, and it ships with Python. We rejected it because the brief says "no database", and at this size the code it saves is small.

### D6. Mark an alarm done after it rings, not before

The watcher records the outcome only when the ring has ended (dismissed, snoozed, or timed out).

- Rejected: mark it done first. A crash during the ring would then lose the alarm silently, which breaks the core promise.
- Cost we accept: a crash or Ctrl+C during the ring means it can ring again on restart (within the 10-minute window) or be reported as missed. A repeated alarm is annoying; a lost one is a bug.

### D7. Standard library only, Python 3.11+, macOS only

- No runtime dependencies. `pytest` for development. A reviewer can run it without installing anything else.
- Sound is played with `afplay` and a built-in macOS sound. If that fails, the terminal bell is used and the watcher says so.
- Rejected: `typer`, `rich` (not needed for five commands), and supporting Linux (untestable here in the time, and an untested claim is worse than a stated limit).

## 5. Behaviour

### Commands

```
alarm add 07:30 --label "Standup" [--daily | --days mon,wed,fri]
alarm add 10m --label "Tea"
alarm list
alarm remove 3
alarm run
```

### Ringing

- The sound loops and the label is shown.
- **Enter** dismisses. **s + Enter** snoozes for 5 minutes. A snooze is saved, so it survives a restart.
- After 2 minutes with no answer the ring stops and the alarm is recorded as unanswered.
- Alarms due at the same moment ring together, and one answer applies to all of them.
- Anything typed in the watcher's terminal before a ring starts is thrown away when it starts. The watcher sits in a tab for hours, and a stray Enter pressed there earlier would otherwise wait in the terminal's buffer and dismiss the next alarm the instant it rang, before anyone heard it. This applies to a real terminal only; input sent through a pipe is kept.
- Setting `ALARM_CLOCK_SOUND=off` makes `alarm run` show alarms without any sound. Everything else behaves the same. The end-to-end test uses it, and it is the only setting the ringer has.

### After an alarm

- A one-off that was dismissed is removed from the list.
- A one-off that was missed or unanswered stays in the list, marked as such, until removed. `list` is the second place you are told about a miss, after the watcher's own message.
- A repeating alarm is scheduled for its next time, and `list` shows its last outcome.

## 6. Structure

```
src/alarm_clock/
  schedule.py      parsing times, next due time, late/missed decision. No file, clock or sound access.
  system_clock.py  the only module that reads the real time and time zone
  store.py         the Alarm record, the JSON file, locking, atomic save
  ringer.py        sound, terminal bell fallback, reading the answer
  watcher.py       the run loop: store + schedule + ringer
  cli.py           argument parsing and output, and where the alarms are kept
  __main__.py      lets `python -m alarm_clock` run without installing
tests/
  conftest.py      values shared by the test files
```

`schedule.py` takes the current time and time zone as arguments. That is what makes midnight, weekday and daylight-saving cases testable in milliseconds, without waiting or patching the system clock. `system_clock.py` is the one place those two values are read from the system; everything else is handed them.

The `Alarm` record lives in `store.py` because it is the thing that is stored. It holds no scheduling rules of its own: `Alarm.check` passes its fields to `schedule.py`.

`cli.py` decides where the alarms are kept: the folder in D5, or the folder named by `ALARM_CLOCK_HOME` if that is set. The tests use it so they never touch real alarms.

Alarm ids are small integers that are never reused, so `alarm remove 3` cannot hit a different alarm than the one you saw.

## 7. Validation

1. **Unit tests with an injected clock:** time parsing, "already passed means tomorrow", midnight rollover, weekday selection, daylight-saving gap and repeat (in a zone that has them, such as `Europe/London`), late within 10 minutes, missed after 10 minutes, several missed days giving one summary, snooze.
2. **Storage tests:** two writers do not lose an update, a corrupt file is reported and left untouched, a second watcher is refused.
3. **End-to-end test:** start the real program as a subprocess with a temporary data folder (`ALARM_CLOCK_HOME`) and sound disabled (`ALARM_CLOCK_SOUND=off`), add an alarm a few seconds away, and check that it rings exactly once.
4. **Manual checks, on the recording:** hear the sound; put the laptop to sleep past an alarm and check the late and missed reports. Sleep is the riskiest assumption and automated tests cannot cover it.

The README will state what was tested automatically, what was tested by hand, and what was not tested.

## 8. Plan

Five commits, each reviewed before the next starts:

1. This document.
2. `schedule.py` with its tests.
3. `store.py`, and `add`, `list`, `remove`.
4. `run`: the watcher, ringing, snooze.
5. End-to-end test, README, fixes.

If time runs short, cut in this order: snooze, then chosen weekdays. Never the late/missed handling, and never the tests.

## 9. What comes next

- A `launchd` agent so alarms ring without an open terminal, with a notification to dismiss from.
- A scheduler library for repeating alarms (see D2).
- Linux support, with a real test run.
