import unittest
from datetime import datetime, timezone

from nudge.mail_triage import classify, sensitive


NOW = datetime(2027, 1, 21, 8, tzinfo=timezone.utc).timestamp()


def row(title, **extra):
    return {
        "id": "gmail:a12",
        "title": title,
        "url": "https://mail.google.com/mail/u/0/#inbox/a12",
        "sender_email": "Person <owner-contact@example.edu>",
        "received_epoch": NOW - 3600,
        **extra,
    }


class MailTriageTest(unittest.TestCase):
    def test_strict_future_deadline_and_no_snippet_in_summary(self):
        entry = row("Database lab submission deadline: 2027-01-22T14:00:00+05:30",
                    detail="Unique private message text; submit your completed work.")
        card = classify("gmail", entry, NOW)
        self.assertEqual((card["category"], card["priority"], card["action"]), ("academic", "urgent", "submit"))
        self.assertEqual(card["deadline"], datetime(2027, 1, 22, 8, 30, tzinfo=timezone.utc).timestamp())
        self.assertNotIn("Unique private message", str(card))
        self.assertNotIn("owner-contact", str(card))
        self.assertEqual(card["url"], entry["url"])

    def test_urgency_requires_action_marker_and_recent_message_for_relative_date(self):
        entry = row("Assignment due tomorrow", priority="important")
        self.assertEqual(classify("gmail", entry, NOW)["priority"], "urgent")
        self.assertIsNone(classify("gmail", entry, NOW)["deadline"])
        for overrides in ({"priority": "normal"}, {"received_epoch": NOW-86401}, {"received_epoch": None}):
            card = classify("gmail", {**entry, **overrides}, NOW)
            self.assertEqual(card["priority"], "high")
        for title in ("URGENT!! Exam newsletter", "URGENT!! Action required", "Faculty update, no action required"):
            with self.subTest(title=title):
                self.assertNotEqual(classify("gmail", row(title, priority=True), NOW)["priority"], "urgent")

    def test_ambiguous_conflicting_tentative_and_forwarded_dates_do_not_escalate(self):
        for title in (
            "Assignment submission deadline: 2027-01-22T14:00:00",
            "Assignment submission deadline: 2027-01-22T14:00:00Z or later",
            "Tentative assignment submission deadline: 2027-01-22T14:00:00Z",
            "Fwd: Assignment submission deadline: 2027-01-22T14:00:00Z",
            "Assignment submission deadline: 2027-01-20T14:00:00Z",
        ):
            with self.subTest(title=title):
                card = classify("gmail", row(title), NOW)
                self.assertIsNone(card["deadline"])
                self.assertNotEqual(card["priority"], "urgent")

    def test_mail_categories_promotion_and_profile(self):
        cases = [
            ("Internship interview update", "career"),
            ("GitHub pull request: please review", "open-source"),
            ("amFOSS committee workshop", "club"),
            ("Lunch next week", "personal"),
            ("Career newsletter", "promotion"),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(classify("gmail", row(title), NOW)["category"], expected)
        promotion = row("Internship applications close today", is_bulk=True, priority=True)
        self.assertEqual(classify("gmail", promotion, NOW)["priority"], "low")
        plain = classify("gmail", row("Internship interview update"), NOW)
        matching = classify("gmail", row("Internship interview update"), NOW, {"goals": ["internship"]})
        self.assertGreater(matching["score"], plain["score"])
        self.assertEqual(matching["priority"], plain["priority"])

    def test_credentials_suppressed_subjects_and_link_validation(self):
        cases = [
            row("Your OTP is 012345"),
            row("Code: 123456"),
            row("Account update", detail="Use this code: y9p7x"),
            row("Account update", detail="Password: example-token"),
            row("Unknown login attempt"),
            row("An update", sender_email="Security <security@service.example>"),
        ]
        for entry in cases:
            self.assertTrue(sensitive(entry))
            self.assertIsNone(classify("gmail", entry, NOW))
        self.assertFalse(sensitive(row("Faculty update", detail="Reach the faculty at exam-office@example.edu.")))
        private = classify("gmail", row("Contact exam-office@example.edu now",
                                       url="https://mail.google.com/mail/u/0/?continue=https://other.example/#inbox/a12"), NOW)
        self.assertEqual(private["title"], "Subject withheld for privacy")
        self.assertEqual(private["url"], "")
        self.assertEqual(classify("gmail", row("Contact https://other.example"), NOW)["title"],
                         "Subject withheld for privacy")
        for url in ("https://mail.google.com@other.example/mail/u/0/#inbox/a12",
                    "https://mail.google.com/track/a12", "https://mail.google.com:8443/mail/u/0/#inbox/a12"):
            self.assertFalse(classify("gmail", row("School news", url=url), NOW)["url"])
        valid = "https://outlook.office365.com/owa/?ItemID=AAMk012%3D&exvsurl=1&viewmodel=ReadMessageItem"
        self.assertEqual(classify("outlook", row("School news", url=valid), NOW)["url"], valid)

    def test_invalid_input_is_ignored(self):
        self.assertIsNone(classify("calendar", row("Faculty note"), NOW))
        self.assertIsNone(classify("gmail", {"title": "Faculty note"}, NOW))
        self.assertIsNone(classify("gmail", row("Faculty note"), datetime(2027, 1, 21)))
