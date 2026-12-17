from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import KOLKATA, ist

from alarm_clock.schedule import (
    EVERY_DAY,
    GRACE,
    Action,
    ScheduleError,
    check_once,
    check_repeat,
    check_snoozed_repeat,
    describe_due,
    humanize,
    next_occurrence,
    parse_days,
    parse_when,
)

# Clocks go forward on 28 Mar 2027 (01:00 becomes 02:00)
# and back on 31 Oct 2027 (02:00 becomes 01:00).
LONDON = ZoneInfo("Europe/London")

MON, TUE, WED, THU, FRI, SAT, SUN = range(7)


def utc(*parts):
    return datetime(*parts, tzinfo=UTC)


# --- parse_when ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("07:30", time(7, 30)),
        ("7:30", time(7, 30)),
        ("0:00", time(0, 0)),
        ("23:59", time(23, 59)),
        ("7:30am", time(7, 30)),
        ("7:30PM", time(19, 30)),
        ("7:30 pm", time(19, 30)),
        ("  07:30  ", time(7, 30)),
        ("12:00am", time(0, 0)),  # midnight
        ("12:15pm", time(12, 15)),  # just after noon
    ],
)
def test_parse_clock_time(text, expected):
    assert parse_when(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10m", timedelta(minutes=10)),
        ("2h", timedelta(hours=2)),
        ("45s", timedelta(seconds=45)),
        ("1h30m", timedelta(hours=1, minutes=30)),
        ("1m30s", timedelta(seconds=90)),
        ("90M", timedelta(minutes=90)),
    ],
)
def test_parse_delay(text, expected):
    assert parse_when(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "7",  # 7 what? 07:00, 7 minutes?
        "7am",  # not a format we accept; the error lists the ones we do
        "24:00",
        "7:60",
        "7:5",
        "13:00pm",
        "0:30am",
        "07:30:00",
        "m",
        "0m",
        "0h0m0s",
        "30m1h",  # units out of order
        "-5m",
        "1.5h",
        "10 m",
        "tomorrow",
        "999999h",  # over a year
        "9" * 5000 + "h",
    ],
)
def test_parse_when_rejects(text):
    with pytest.raises(ScheduleError):
        parse_when(text)


def test_parse_error_names_the_input_and_the_formats():
    with pytest.raises(ScheduleError) as error:
        parse_when("tomorrow")
    assert "'tomorrow'" in str(error.value)
    assert "07:30" in str(error.value)
    assert "10m" in str(error.value)


# --- parse_days ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("mon,wed,fri", {MON, WED, FRI}),
        ("Mon, WED", {MON, WED}),
        ("sun", {SUN}),
        ("sat,sat", {SAT}),
        ("mon,tue,wed,thu,fri,sat,sun", EVERY_DAY),
    ],
)
def test_parse_days(text, expected):
    assert parse_days(text) == expected


@pytest.mark.parametrize("text", ["", "mon,", ",mon", "monday", "xyz", "mon wed", "1"])
def test_parse_days_rejects(text):
    with pytest.raises(ScheduleError):
        parse_days(text)


# --- next_occurrence: ordinary days ----------------------------------------


def test_time_later_today_is_today():
    result = next_occurrence(time(7, 30), EVERY_DAY, ist(2026, 12, 17, 6, 0), KOLKATA)
    assert result == ist(2026, 12, 17, 7, 30)


def test_time_already_passed_today_is_tomorrow():
    result = next_occurrence(time(7, 30), EVERY_DAY, ist(2026, 12, 17, 21, 48), KOLKATA)
    assert result == ist(2026, 12, 18, 7, 30)


def test_the_exact_minute_counts_as_passed():
    on_the_dot = ist(2026, 12, 17, 7, 30)
    assert next_occurrence(time(7, 30), EVERY_DAY, on_the_dot, KOLKATA) == ist(
        2026, 12, 18, 7, 30
    )
    just_after = ist(2026, 12, 17, 7, 30, 20)
    assert next_occurrence(time(7, 30), EVERY_DAY, just_after, KOLKATA) == ist(
        2026, 12, 18, 7, 30
    )
    just_before = ist(2026, 12, 17, 7, 29, 59)
    assert next_occurrence(time(7, 30), EVERY_DAY, just_before, KOLKATA) == ist(
        2026, 12, 17, 7, 30
    )


def test_rolls_over_midnight_into_the_new_year():
    result = next_occurrence(
        time(0, 0), EVERY_DAY, ist(2026, 12, 31, 23, 59, 30), KOLKATA
    )
    assert result == ist(2027, 1, 1, 0, 0)


def test_result_is_in_utc():
    result = next_occurrence(time(7, 30), EVERY_DAY, ist(2026, 12, 17, 6, 0), KOLKATA)
    assert result.utcoffset() == timedelta(0)
    assert (result.hour, result.minute) == (2, 0)  # 07:30 in Kolkata is 02:00 UTC


def test_same_wall_clock_time_is_a_different_instant_in_another_zone():
    after = utc(2026, 12, 17, 0, 0)
    assert next_occurrence(time(7, 30), EVERY_DAY, after, KOLKATA) == utc(
        2026, 12, 17, 2, 0
    )
    assert next_occurrence(time(7, 30), EVERY_DAY, after, LONDON) == utc(
        2026, 12, 17, 7, 30
    )


def test_naive_datetime_is_refused():
    with pytest.raises(ValueError, match="naive"):
        next_occurrence(time(7, 30), EVERY_DAY, datetime(2026, 12, 17, 6, 0), KOLKATA)


def test_no_days_is_refused():
    with pytest.raises(ValueError, match="days"):
        next_occurrence(time(7, 30), frozenset(), ist(2026, 12, 17, 6, 0), KOLKATA)


# --- next_occurrence: weekdays (17 Dec 2026 is a Thursday) -----------------


def test_thursday_is_a_thursday():
    assert ist(2026, 12, 17).weekday() == THU


def test_skips_to_the_next_chosen_day():
    days = frozenset({MON, WED, FRI})
    thursday_noon = ist(2026, 12, 17, 12, 0)
    assert next_occurrence(time(9, 0), days, thursday_noon, KOLKATA) == ist(
        2026, 12, 18, 9, 0
    )


def test_skips_the_weekend():
    days = frozenset({MON, WED, FRI})
    friday_after_alarm = ist(2026, 12, 18, 10, 0)
    assert next_occurrence(time(9, 0), days, friday_after_alarm, KOLKATA) == ist(
        2026, 12, 21, 9, 0
    )


def test_chosen_day_is_today_and_time_has_not_passed():
    result = next_occurrence(
        time(9, 0), frozenset({THU}), ist(2026, 12, 17, 8, 0), KOLKATA
    )
    assert result == ist(2026, 12, 17, 9, 0)


def test_chosen_day_is_today_and_time_has_passed_waits_a_week():
    result = next_occurrence(
        time(9, 0), frozenset({THU}), ist(2026, 12, 17, 9, 0, 1), KOLKATA
    )
    assert result == ist(2026, 12, 24, 9, 0)


# --- next_occurrence: daylight saving --------------------------------------
# Expected values are written in UTC so that the tests do not themselves
# depend on how an ambiguous local time is read.


def test_wall_clock_time_is_kept_across_a_clock_change():
    saturday = next_occurrence(time(7, 30), EVERY_DAY, utc(2027, 3, 27, 0, 0), LONDON)
    sunday = next_occurrence(time(7, 30), EVERY_DAY, saturday, LONDON)

    assert saturday == utc(2027, 3, 27, 7, 30)  # winter time: UTC+0
    assert sunday == utc(2027, 3, 28, 6, 30)  # summer time: UTC+1
    assert sunday - saturday == timedelta(hours=23)
    assert sunday.astimezone(LONDON).time() == time(7, 30)


def test_a_skipped_time_rings_at_the_shifted_time():
    # 01:30 does not exist on 28 Mar 2027 in London: 01:00 jumps to 02:00.
    result = next_occurrence(time(1, 30), EVERY_DAY, utc(2027, 3, 27, 12, 0), LONDON)

    assert result == utc(2027, 3, 28, 1, 30)
    assert result.astimezone(LONDON).time() == time(2, 30)


def test_the_day_after_a_skipped_time_is_back_to_normal():
    shifted = utc(2027, 3, 28, 1, 30)
    result = next_occurrence(time(1, 30), EVERY_DAY, shifted, LONDON)

    assert result == utc(2027, 3, 29, 0, 30)
    assert result.astimezone(LONDON).time() == time(1, 30)


def test_a_repeated_time_uses_the_first():
    # 01:30 happens twice on 31 Oct 2027 in London: at 00:30 UTC and 01:30 UTC.
    result = next_occurrence(time(1, 30), EVERY_DAY, utc(2027, 10, 30, 12, 0), LONDON)
    assert result == utc(2027, 10, 31, 0, 30)


def test_a_repeated_time_does_not_ring_the_second_time():
    first = utc(2027, 10, 31, 0, 30)
    second = utc(2027, 10, 31, 1, 30)
    assert second.astimezone(LONDON).time() == time(1, 30)  # the clock reads 01:30 again

    assert next_occurrence(time(1, 30), EVERY_DAY, first, LONDON) == utc(
        2027, 11, 1, 1, 30
    )
    verdict = check_repeat(time(1, 30), EVERY_DAY, after=first, now=second, tz=LONDON)
    assert verdict.action is Action.WAIT


# --- check_once: on time, late, missed -------------------------------------

DUE = utc(2026, 12, 17, 9, 0)


def test_once_before_it_is_due_waits():
    verdict = check_once(DUE, DUE - timedelta(seconds=1))
    assert verdict.action is Action.WAIT
    assert verdict.due == DUE
    assert verdict.missed == ()


def test_once_on_time_rings():
    verdict = check_once(DUE, DUE)
    assert verdict.action is Action.RING
    assert verdict.late_by == timedelta(0)


def test_once_a_little_late_rings_and_says_how_late():
    verdict = check_once(DUE, DUE + timedelta(minutes=3, seconds=20))
    assert verdict.action is Action.RING
    assert verdict.late_by == timedelta(minutes=3, seconds=20)
    assert verdict.missed == ()


def test_once_exactly_at_the_limit_still_rings():
    assert GRACE == timedelta(minutes=10)
    assert check_once(DUE, DUE + GRACE).action is Action.RING


def test_once_past_the_limit_is_missed_not_rung():
    verdict = check_once(DUE, DUE + GRACE + timedelta(seconds=1))
    assert verdict.action is Action.MISSED
    assert verdict.due == DUE
    assert verdict.missed == (DUE,)
    assert verdict.late_by == GRACE + timedelta(seconds=1)


def test_once_accepts_times_in_different_zones():
    verdict = check_once(ist(2026, 12, 17, 14, 30), utc(2026, 12, 17, 9, 2))
    assert verdict.action is Action.RING
    assert verdict.late_by == timedelta(minutes=2)


# --- check_repeat ----------------------------------------------------------

NINE = time(9, 0)


def test_repeat_not_due_yet_waits_for_the_next_one():
    verdict = check_repeat(
        NINE, EVERY_DAY, after=ist(2026, 12, 16, 9, 0), now=ist(2026, 12, 17, 8, 59), tz=KOLKATA
    )
    assert verdict.action is Action.WAIT
    assert verdict.due == ist(2026, 12, 17, 9, 0)


def test_repeat_on_time_rings():
    verdict = check_repeat(
        NINE, EVERY_DAY, after=ist(2026, 12, 16, 9, 0), now=ist(2026, 12, 17, 9, 0), tz=KOLKATA
    )
    assert verdict.action is Action.RING
    assert verdict.due == ist(2026, 12, 17, 9, 0)
    assert verdict.late_by == timedelta(0)
    assert verdict.missed == ()


def test_repeat_a_little_late_rings_and_says_how_late():
    verdict = check_repeat(
        NINE, EVERY_DAY, after=ist(2026, 12, 16, 9, 0), now=ist(2026, 12, 17, 9, 5), tz=KOLKATA
    )
    assert verdict.action is Action.RING
    assert verdict.late_by == timedelta(minutes=5)


def test_repeat_past_the_limit_is_missed():
    verdict = check_repeat(
        NINE, EVERY_DAY, after=ist(2026, 12, 16, 9, 0), now=ist(2026, 12, 17, 9, 11), tz=KOLKATA
    )
    assert verdict.action is Action.MISSED
    assert verdict.missed == (ist(2026, 12, 17, 9, 0),)


def test_repeat_several_missed_days_give_one_verdict():
    verdict = check_repeat(
        NINE, EVERY_DAY, after=ist(2026, 12, 14, 9, 0), now=ist(2026, 12, 17, 15, 0), tz=KOLKATA
    )
    assert verdict.action is Action.MISSED
    assert verdict.due == ist(2026, 12, 17, 9, 0)
    assert verdict.late_by == timedelta(hours=6)
    assert verdict.missed == (
        ist(2026, 12, 15, 9, 0),
        ist(2026, 12, 16, 9, 0),
        ist(2026, 12, 17, 9, 0),
    )


def test_repeat_rings_todays_and_reports_the_earlier_ones_as_missed():
    verdict = check_repeat(
        NINE, EVERY_DAY, after=ist(2026, 12, 14, 9, 0), now=ist(2026, 12, 17, 9, 4), tz=KOLKATA
    )
    assert verdict.action is Action.RING
    assert verdict.due == ist(2026, 12, 17, 9, 0)
    assert verdict.late_by == timedelta(minutes=4)
    assert verdict.missed == (ist(2026, 12, 15, 9, 0), ist(2026, 12, 16, 9, 0))


@pytest.mark.parametrize(
    "now", [ist(2026, 12, 17, 9, 4), ist(2026, 12, 17, 15, 0)], ids=["rung", "missed"]
)
def test_repeat_once_handled_waits_for_the_next_day(now):
    first = check_repeat(NINE, EVERY_DAY, after=ist(2026, 12, 14, 9, 0), now=now, tz=KOLKATA)
    assert first.action is not Action.WAIT

    second = check_repeat(NINE, EVERY_DAY, after=first.due, now=now, tz=KOLKATA)
    assert second.action is Action.WAIT
    assert second.due == ist(2026, 12, 18, 9, 0)
    assert second.missed == ()


def test_repeat_only_chosen_days_count_as_missed():
    days = frozenset({MON, WED, FRI})
    verdict = check_repeat(
        NINE, days, after=ist(2026, 12, 14, 9, 0), now=ist(2026, 12, 19, 12, 0), tz=KOLKATA
    )
    assert verdict.action is Action.MISSED
    assert verdict.missed == (ist(2026, 12, 16, 9, 0), ist(2026, 12, 18, 9, 0))


def test_repeat_new_alarm_does_not_report_the_past():
    created = ist(2026, 12, 17, 9, 30)
    verdict = check_repeat(NINE, EVERY_DAY, after=created, now=created, tz=KOLKATA)
    assert verdict.action is Action.WAIT
    assert verdict.due == ist(2026, 12, 18, 9, 0)


def test_repeat_fails_loudly_instead_of_hanging(monkeypatch):
    # If next_occurrence ever stopped moving forward, check_repeat would loop
    # forever. Found by breaking the code on purpose: the test run hung.
    stuck = ist(2026, 12, 17, 9, 0)
    monkeypatch.setattr("alarm_clock.schedule.next_occurrence", lambda *args: stuck)

    with pytest.raises(RuntimeError, match="move forward"):
        check_repeat(
            NINE, EVERY_DAY, after=ist(2026, 12, 16, 9, 0), now=ist(2026, 12, 17, 9, 5), tz=KOLKATA
        )


# --- check_snoozed_repeat --------------------------------------------------
# Daily at 09:00. Friday's alarm rang and was snoozed until 09:05.

FRIDAY = ist(2026, 12, 18, 9, 0)
SNOOZE_TIME = ist(2026, 12, 18, 9, 5)


def snoozed_daily(now):
    return check_snoozed_repeat(SNOOZE_TIME, NINE, EVERY_DAY, after=FRIDAY, now=now, tz=KOLKATA)


def test_snoozed_repeat_waits_for_the_snooze():
    verdict = snoozed_daily(ist(2026, 12, 18, 9, 4))
    assert verdict.action is Action.WAIT
    assert verdict.due == SNOOZE_TIME


def test_snoozed_repeat_rings_the_snooze_on_time_or_a_little_late():
    on_time = snoozed_daily(SNOOZE_TIME)
    assert (on_time.action, on_time.due, on_time.missed) == (Action.RING, SNOOZE_TIME, ())

    late = snoozed_daily(SNOOZE_TIME + GRACE)
    assert (late.action, late.due, late.late_by) == (Action.RING, SNOOZE_TIME, GRACE)
    assert late.missed == ()


def test_snoozed_repeat_missed_snooze_alone_is_one_miss():
    verdict = snoozed_daily(ist(2026, 12, 18, 10, 0))
    assert verdict.action is Action.MISSED
    assert verdict.due == SNOOZE_TIME
    assert verdict.missed == (SNOOZE_TIME,)


def test_snoozed_repeat_missed_snooze_and_missed_days_are_one_verdict():
    verdict = snoozed_daily(ist(2026, 12, 21, 15, 0))  # Monday afternoon
    assert verdict.action is Action.MISSED
    assert verdict.due == ist(2026, 12, 21, 9, 0)
    assert verdict.late_by == timedelta(hours=6)
    assert verdict.missed == (
        SNOOZE_TIME,
        ist(2026, 12, 19, 9, 0),
        ist(2026, 12, 20, 9, 0),
        ist(2026, 12, 21, 9, 0),
    )


def test_snoozed_repeat_missed_snooze_still_lets_todays_alarm_ring():
    verdict = snoozed_daily(ist(2026, 12, 19, 9, 2))  # Saturday, two minutes late
    assert verdict.action is Action.RING
    assert verdict.due == ist(2026, 12, 19, 9, 0)
    assert verdict.late_by == timedelta(minutes=2)
    assert verdict.missed == (SNOOZE_TIME,)


# --- humanize and describe_due ---------------------------------------------


@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        (timedelta(0), "0s"),
        (timedelta(seconds=45), "45s"),
        (timedelta(seconds=90), "1m 30s"),
        (timedelta(minutes=10), "10m"),
        (timedelta(hours=1), "1h"),
        (timedelta(hours=9, minutes=42, seconds=30), "9h 42m"),
        (timedelta(hours=25), "1d 1h"),
        (timedelta(days=1, minutes=5), "1d"),
        (timedelta(seconds=-5), "0s"),
        (timedelta(milliseconds=999), "0s"),
    ],
)
def test_humanize(delta, expected):
    assert humanize(delta) == expected


def test_describe_due_matches_the_design_doc_example():
    now = ist(2026, 12, 17, 21, 48)
    due = next_occurrence(time(7, 30), EVERY_DAY, now, KOLKATA)
    assert describe_due(due, now, KOLKATA) == "Fri 18 Dec 07:30 (in 9h 42m)"
