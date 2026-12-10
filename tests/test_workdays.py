import unittest
from datetime import date

from darkfactory.workdays import (add_workdays, easter_sunday, holiday_name, is_holiday, is_workday,
                                  next_workday, non_workday_reason, public_holidays, workdays_between)

# https://www.gov.za/about-sa/public-holidays, read 2026-12-10 (the page lists 2026 and 2027).
GOV_ZA = {
    2026: ["2026-01-01", "2026-03-21", "2026-04-03", "2026-04-06", "2026-04-27", "2026-05-01", "2026-06-16",
           "2026-08-09", "2026-08-10", "2026-09-24", "2026-12-16", "2026-12-25", "2026-12-26"],
    2027: ["2027-01-01", "2027-03-21", "2027-03-22", "2027-03-26", "2027-03-29", "2027-04-27", "2027-05-01",
           "2027-06-16", "2027-08-09", "2027-09-24", "2027-12-16", "2027-12-25", "2027-12-26"],
}


class Easter(unittest.TestCase):
    def test_known_dates(self):
        known = {2019: date(2019, 4, 21), 2022: date(2022, 4, 17), 2024: date(2024, 3, 31), 2025: date(2025, 4, 20),
                 2026: date(2026, 4, 5), 2027: date(2027, 3, 28), 2038: date(2038, 4, 25)}
        for year, expected in known.items():
            self.assertEqual(easter_sunday(year), expected, year)


class PublicHolidays(unittest.TestCase):
    def test_matches_official_list(self):
        for year, official in GOV_ZA.items():
            computed = {d.isoformat() for d in public_holidays(year)}
            if year == 2027:
                # gov.za omits the observed Monday for Sunday 26 December; the Act makes it a holiday.
                self.assertEqual(computed - set(official), {"2027-12-27"})
                computed.discard("2027-12-27")
            self.assertEqual(computed, set(official), year)

    def test_names(self):
        self.assertEqual(holiday_name(date(2026, 12, 16)), "Day of Reconciliation")
        self.assertEqual(holiday_name(date(2026, 4, 3)), "Good Friday")
        self.assertEqual(holiday_name(date(2026, 4, 6)), "Family Day")
        self.assertIsNone(holiday_name(date(2026, 12, 15)))

    def test_sunday_holiday_is_observed_on_monday(self):
        self.assertTrue(is_holiday(date(2026, 8, 10)))   # 9 Aug 2026 is a Sunday
        self.assertTrue(is_holiday(date(2027, 3, 22)))   # 21 Mar 2027 is a Sunday
        self.assertTrue(is_holiday(date(2023, 1, 2)))    # 1 Jan 2023 is a Sunday
        self.assertTrue(is_holiday(date(2021, 12, 27)))  # 26 Dec 2021 is a Sunday

    def test_saturday_holiday_has_no_substitute(self):
        self.assertTrue(is_holiday(date(2026, 3, 21)))   # Saturday
        self.assertFalse(is_holiday(date(2026, 3, 23)))
        self.assertFalse(is_holiday(date(2026, 12, 28)))  # 26 Dec 2026 is a Saturday

    def test_good_friday_and_family_day_follow_easter(self):
        for year in range(2015, 2041):
            e = easter_sunday(year)
            self.assertEqual(holiday_name(date.fromordinal(e.toordinal() - 2)), "Good Friday")
            self.assertEqual(holiday_name(date.fromordinal(e.toordinal() + 1)), "Family Day")

    def test_always_twelve_distinct_rule_holidays_or_more(self):
        for year in range(2000, 2100):
            self.assertGreaterEqual(len(public_holidays(year)), 12, year)

    def test_christmas_on_sunday_2022(self):
        days = public_holidays(2022)
        self.assertIn(date(2022, 12, 26), days)
        self.assertIn(date(2022, 12, 27), days)   # proclaimed

    def test_proclaimed_one_off(self):
        self.assertTrue(is_holiday(date(2024, 5, 29)))


class WorkingDays(unittest.TestCase):
    def test_weekend_and_holiday_are_not_workdays(self):
        self.assertFalse(is_workday(date(2026, 12, 12)))   # Saturday
        self.assertFalse(is_workday(date(2026, 12, 13)))   # Sunday
        self.assertFalse(is_workday(date(2026, 12, 16)))   # Wednesday, holiday
        self.assertTrue(is_workday(date(2026, 12, 14)))
        self.assertTrue(is_workday(date(2026, 12, 17)))

    def test_reasons(self):
        self.assertEqual(non_workday_reason(date(2026, 12, 12)), "a Saturday")
        self.assertEqual(non_workday_reason(date(2026, 12, 13)), "a Sunday")
        self.assertEqual(non_workday_reason(date(2026, 12, 16)), "Day of Reconciliation")
        self.assertIsNone(non_workday_reason(date(2026, 12, 14)))

    def test_next_workday(self):
        self.assertEqual(next_workday(date(2026, 12, 15)), date(2026, 12, 17))   # skips the 16th
        self.assertEqual(next_workday(date(2026, 12, 11)), date(2026, 12, 14))   # skips the weekend

    def test_add_workdays(self):
        self.assertEqual(add_workdays(date(2026, 12, 14), 0), date(2026, 12, 14))
        self.assertEqual(add_workdays(date(2026, 12, 14), 1), date(2026, 12, 15))
        self.assertEqual(add_workdays(date(2026, 12, 14), 2), date(2026, 12, 17))   # 16 Dec skipped
        self.assertEqual(add_workdays(date(2026, 12, 23), 2), date(2026, 12, 28))   # 25 Fri, 26-27 weekend, 28 Mon
        self.assertEqual(add_workdays(date(2026, 12, 17), -2), date(2026, 12, 14))
        self.assertEqual(add_workdays(date(2026, 12, 12), 1), date(2026, 12, 14))   # from a Saturday

    def test_workdays_between(self):
        self.assertEqual(workdays_between(date(2026, 12, 14), date(2026, 12, 18)), 4)
        self.assertEqual(workdays_between(date(2026, 12, 18), date(2026, 12, 14)), 0)
        self.assertEqual(workdays_between(date(2026, 12, 14), date(2026, 12, 14)), 1)


if __name__ == "__main__":
    unittest.main()
