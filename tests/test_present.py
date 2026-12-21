"""Presentation helpers: dates, ages, status words and Project names in plain words."""

import unittest
from datetime import UTC, date, datetime, timedelta

from offline import OfflineTestCase
from support import DriveAppCase
from test_projects import load_projects

import present
from gateway import Gateway
from outbox import Outbox

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


class HumanDateTests(OfflineTestCase):
    def test_a_date_reads_as_day_month_year_without_a_leading_zero(self):
        self.assertEqual(present.human_date("2026-11-02"), "2 Nov 2026")
        self.assertEqual(present.human_date("2026-01-15"), "15 Jan 2026")

    def test_a_timestamp_with_offset_and_microseconds_reads_as_its_date(self):
        self.assertEqual(present.human_date("2026-11-02T14:30:05.123456+08:00"), "2 Nov 2026")
        self.assertEqual(present.human_date("2026-11-02T14:30:05Z"), "2 Nov 2026")

    def test_date_and_datetime_objects_are_accepted(self):
        self.assertEqual(present.human_date(date(2026, 11, 2)), "2 Nov 2026")
        self.assertEqual(present.human_date(datetime(2026, 11, 2, 9, 0)), "2 Nov 2026")

    def test_missing_blank_and_invalid_dates_are_a_dash(self):
        for value in (None, "", "   ", "not a date", "2026-13-45", 42):
            self.assertEqual(present.human_date(value), "—", repr(value))

    def test_the_full_date_adds_the_weekday_and_the_time_when_there_is_one(self):
        self.assertEqual(present.full_date("2026-11-02"), "Monday 2 November 2026")
        self.assertEqual(
            present.full_date("2026-11-02T14:30:05.123456+08:00"),
            "Monday 2 November 2026, 14:30",
        )
        for value in (None, "", "garbage"):
            self.assertEqual(present.full_date(value), "—")


class RelativeAgeTests(OfflineTestCase):
    def age(self, value, now=NOW):
        return present.relative_age(value, now=now)

    def test_days_are_a_number_and_d(self):
        self.assertEqual(self.age("2026-10-31"), "30 d")
        self.assertEqual(self.age("2026-11-29"), "1 d")
        self.assertEqual(self.age("2026-11-30"), "today")
        self.assertEqual(self.age("2025-11-30"), "365 d")

    def test_under_a_day_reads_in_hours_and_minutes(self):
        self.assertEqual(self.age("2026-11-30T10:00:00+00:00"), "2 h ago")
        self.assertEqual(self.age("2026-11-30T11:15:00+00:00"), "45 min ago")
        self.assertEqual(self.age("2026-11-30T11:59:40+00:00"), "just now")
        self.assertEqual(self.age("2026-11-29T13:00:00+00:00"), "23 h ago")

    def test_a_full_day_or_more_is_in_days_even_with_a_time(self):
        self.assertEqual(self.age("2026-10-31T12:00:00.000001+00:00"), "29 d")
        self.assertEqual(self.age("2026-10-31T12:00:00+00:00"), "30 d")
        self.assertEqual(self.age("2026-10-31T11:00:00+00:00"), "30 d")

    def test_the_offset_is_respected(self):
        self.assertEqual(self.age("2026-11-30T18:00:00+08:00"), "2 h ago")

    def test_missing_invalid_and_future_values_are_a_dash(self):
        for value in (None, "", " ", "nonsense", "2026-12-25"):
            self.assertEqual(self.age(value), "—", repr(value))

    def test_it_defaults_to_the_current_time(self):
        two_hours = (datetime.now(UTC) - timedelta(hours=2, minutes=1)).isoformat()
        self.assertEqual(present.relative_age(two_hours), "2 h ago")


class StatusTests(OfflineTestCase):
    def test_status_words_are_sentence_case(self):
        self.assertEqual(present.status_label("in custody"), "In custody")
        self.assertEqual(present.status_label("released"), "Released")
        self.assertEqual(present.status_label("retired"), "Retired")
        self.assertEqual(present.status_label("unknown"), "Unknown")

    def test_spelling_variants_of_the_api_value_are_accepted(self):
        self.assertEqual(present.status_label("IN_CUSTODY"), "In custody")
        self.assertEqual(present.status_label(" Released "), "Released")

    def test_missing_or_unrecognised_status_is_unknown(self):
        for value in (None, "", "lost somewhere"):
            self.assertEqual(present.status_label(value), "Unknown", repr(value))

    def test_each_status_has_its_pill_tone(self):
        self.assertEqual(present.status_tone("in custody"), "green")
        self.assertEqual(present.status_tone("released"), "amber")
        self.assertEqual(present.status_tone("retired"), "grey")
        self.assertEqual(present.status_tone("unknown"), "outline")
        self.assertEqual(present.status_tone(None), "outline")
        self.assertEqual(present.status_tone("something new"), "outline")


class ProjectDisplayTests(DriveAppCase):
    def setUp(self):
        super().setUp()
        self.gateway = Gateway(self.api.client(), Outbox(self.directory + "/other.json"), 0)

    def test_a_text_only_project_shows_its_name_with_no_unresolved_prefix(self):
        ref = {"page_id": None, "text": "Synthetic text project"}
        self.assertEqual(self.gateway.project_display(ref), "Synthetic text project")
        self.assertTrue(self.gateway.project_is_text_only(ref))

    def test_the_text_only_helper_is_also_available_without_a_gateway(self):
        self.assertTrue(present.is_text_only({"page_id": None, "text": "SYN"}))
        self.assertFalse(present.is_text_only({"page_id": "t6p_" + "0" * 24, "text": None}))
        self.assertFalse(present.is_text_only(None))

    def test_a_missing_reference_is_the_unknown_project_and_not_text_only(self):
        for ref in (None, {"page_id": None, "text": None}):
            self.assertEqual(self.gateway.project_display(ref), "Unknown Project")
            self.assertFalse(self.gateway.project_is_text_only(ref))

    def test_a_registered_project_shows_its_name_and_is_not_text_only(self):
        project = self.api.project("Synthetic alpha")
        ref = {"page_id": project, "text": None}
        self.assertEqual(self.gateway.project_display(ref), "Synthetic alpha")
        self.assertFalse(self.gateway.project_is_text_only(ref))

    def test_pages_show_text_only_projects_without_the_prefix_and_with_a_mark(self):
        load_projects(self)
        html = self.text("/projects")
        self.assertIn("Synthetic text project", html)
        self.assertNotIn("Unresolved", html)
        self.assertIn("not linked to a registered Project", html)

    def test_templates_can_use_the_helpers_as_filters(self):
        env = self.web.application.jinja_env
        render = env.from_string(
            "{{ '2026-11-02'|human_date }}|{{ '2026-11-02'|full_date }}|{{ 'released'|status_label }}"
            "|{{ 'released'|status_tone }}|{{ ''|relative_age }}"
        ).render
        self.assertEqual(render(), "2 Nov 2026|Monday 2 November 2026|Released|amber|—")


if __name__ == "__main__":
    unittest.main()
