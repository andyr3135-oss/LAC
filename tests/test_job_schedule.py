"""Preset jobs: the user picks one of the listed tasks and only chooses a time."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from core import basic_controls, lac_admin, management


class Calendar(unittest.TestCase):
    def test_calendar_accepts_only_listed_days_and_clock(self):
        self.assertEqual(lac_admin.calendar("daily", "03:00"), "*-*-* 03:00:00")
        self.assertEqual(lac_admin.calendar("Sun", "23:59"), "Sun *-*-* 23:59:00")
        for day, at in (("Sunday", "03:00"), ("daily", "24:00"), ("daily", "3:00"), ("daily", "03:00\nExecStart=x"),
                        ("Mon;", "03:00"), ("daily", "03:00:00")):
            with self.subTest(day=day, at=at), self.assertRaises(ValueError):
                lac_admin.calendar(day, at)

    def test_once_is_limited_to_next_24_hours(self):
        now = datetime(2026, 12, 22, 12, 0)
        self.assertEqual(lac_admin.once("2026-12-22 12:01", now), "2026-12-22 12:01")
        self.assertEqual(lac_admin.once("2026-12-23 12:00", now), "2026-12-23 12:00")
        for stamp in ("2026-12-22 12:00", "2026-12-22 11:00", "2026-12-23 12:01", "2026-12-22 12:01:00", "tomorrow"):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                lac_admin.once(stamp, now)

    def test_unit_text_holds_only_the_listed_command(self):
        service, timer = lac_admin.repeat_text("reboot", "Sun *-*-* 04:00:00")
        self.assertIn("ExecStart=/usr/bin/systemctl reboot\n", service)
        self.assertIn("OnCalendar=Sun *-*-* 04:00:00\n", timer)
        self.assertIn("Persistent=false", timer)
        self.assertIn("Persistent=true", lac_admin.repeat_text("refresh", "*-*-* 03:00:00")[1])


class SchedulePlan(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.patch = patch.object(lac_admin, "UNIT_DIR", Path(self.directory.name))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.directory.cleanup()

    def test_repeat_plan_and_duplicate_refusal(self):
        prepared = management.plan("job-repeat", {"job": "refresh", "day": "Mon", "at": "03:30"})
        self.assertEqual(prepared.helper, ("job-repeat", "refresh", "Mon", "03:30"))
        self.assertIn("매주 월요일 03:30", prepared.note)
        self.assertIn("job-repeat", management.HIGH_RISK)
        with self.assertRaises(ValueError):
            management.plan("job-repeat-cancel", {"job": "refresh"})
        (Path(self.directory.name) / "lac-repeat-refresh.timer").write_text("")
        with self.assertRaises(ValueError):
            management.plan("job-repeat", {"job": "refresh", "day": "daily", "at": "03:30"})
        self.assertEqual(management.plan("job-repeat-cancel", {"job": "refresh"}).helper, ("job-repeat-cancel", "refresh"))

    def test_once_plan_uses_browser_datetime_and_rejects_unlisted_jobs(self):
        later = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        prepared = management.plan("job-at", {"job": "reboot", "when": later})
        self.assertEqual(prepared.helper, ("job-at", "reboot", later.replace("T", " ")))
        self.assertIn("다시 시작하면 예약이 사라집니다", prepared.note)
        for job in ("shell", "../x", ""):
            with self.subTest(job=job), self.assertRaises(ValueError):
                management.plan("job-at", {"job": job, "when": later})

    def test_old_helper_is_refused_for_new_schedule_actions(self):
        prepared = management.plan("job-repeat", {"job": "refresh", "day": "daily", "at": "03:00"})
        with patch.object(basic_controls, "installed", return_value=True), \
             patch.object(basic_controls, "current_helper", return_value=False), \
             patch.object(basic_controls, "run") as runner:
            self.assertIn("권한 도구", basic_controls.execute(prepared, {}))
            runner.assert_not_called()


class ScheduleReadback(unittest.TestCase):
    def test_listing_shows_task_kind_and_next_start(self):
        upcoming = int(datetime(2026, 12, 23, 3, 0).timestamp() * 1e6)
        data = [{"unit": "lac-repeat-refresh.timer", "next": upcoming}, {"unit": "lac-job-reboot.timer", "next": None},
                {"unit": "other.timer", "next": upcoming}]
        with patch.object(basic_controls, "run", return_value=json.dumps(data)):
            self.assertEqual(basic_controls.scheduled_jobs(),
                             ["패키지 목록 갱신 · 반복 · 12-23 03:00", "시스템 재부팅 · 1회 · 다음 실행 없음"])


if __name__ == "__main__":
    unittest.main()
