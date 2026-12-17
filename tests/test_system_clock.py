from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

import pytest

from alarm_clock import system_clock


def test_now_is_aware_and_in_utc():
    now = system_clock.now()
    assert now.utcoffset() == timedelta(0)
    assert abs(now - datetime.now().astimezone()) < timedelta(seconds=5)


@pytest.mark.parametrize("value", ["Europe/London", ":Europe/London"])
def test_local_zone_follows_the_tz_variable(monkeypatch, value):
    monkeypatch.setenv("TZ", value)
    assert system_clock.local_zone() == ZoneInfo("Europe/London")


def test_local_zone_reads_the_system_link_when_tz_is_not_set(monkeypatch, tmp_path):
    link = tmp_path / "localtime"
    link.symlink_to("/var/db/timezone/zoneinfo/America/New_York")
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(system_clock, "LOCALTIME_LINK", link)

    assert system_clock.local_zone() == ZoneInfo("America/New_York")


def test_local_zone_has_daylight_saving_rules_not_a_fixed_offset(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/London")
    zone = system_clock.local_zone()

    winter = datetime(2027, 1, 15, 12, 0, tzinfo=zone)
    summer = datetime(2027, 7, 15, 12, 0, tzinfo=zone)
    assert winter.utcoffset() == timedelta(0)
    assert summer.utcoffset() == timedelta(hours=1)


@pytest.mark.parametrize("value", ["Not/AZone", "../../etc/passwd", "Asia"])
def test_an_unusable_zone_name_falls_back_to_the_current_offset(monkeypatch, value):
    monkeypatch.setenv("TZ", value)
    zone = system_clock.local_zone()

    assert isinstance(zone, tzinfo)
    assert zone.utcoffset(datetime.now()) is not None
    assert not system_clock.knows_clock_changes(zone)


def test_knows_clock_changes_tells_a_named_zone_from_a_fixed_offset():
    assert system_clock.knows_clock_changes(ZoneInfo("Europe/London"))
    assert system_clock.knows_clock_changes(ZoneInfo("Asia/Kolkata"))
    assert not system_clock.knows_clock_changes(timezone(timedelta(hours=1)))


def test_local_zone_on_this_machine_is_usable(monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    zone = system_clock.local_zone()
    assert datetime.now(zone).utcoffset() is not None


def test_zone_name_from_link(tmp_path):
    link = tmp_path / "localtime"
    link.symlink_to("/var/db/timezone/zoneinfo/Asia/Kolkata")
    assert system_clock.zone_name_from_link(link) == "Asia/Kolkata"


def test_zone_name_from_link_gives_nothing_when_it_cannot_tell(tmp_path):
    assert system_clock.zone_name_from_link(tmp_path / "missing") == ""

    plain_file = tmp_path / "plain"
    plain_file.write_text("not a link")
    assert system_clock.zone_name_from_link(plain_file) == ""

    elsewhere = tmp_path / "elsewhere"
    elsewhere.symlink_to("/somewhere/else")
    assert system_clock.zone_name_from_link(elsewhere) == ""
