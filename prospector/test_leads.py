import datetime
import importlib.util
import json
import os
import socket
import unittest
import tempfile
from unittest.mock import patch
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("closer_leads_test", os.path.join(HERE, "leads.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
EXAMPLE = os.path.join(HERE, "..", "pipeline", "pipeline.example.json")
if not os.path.exists(EXAMPLE):
    EXAMPLE = os.path.join(HERE, "vendor", "pipeline.example.json")

GOOD = ('<html><head><title>Good Dental</title><meta name="viewport" content="width=device-width"></head>'
        '<body><a href="https://calendly.com/good">Book online</a><script>gtag("config","AW-123456789")</script>'
        '<div>Reviews</div></body></html>')
BARE = "<html><head><title>Harbor Lane Dental | Austin</title></head><body><p>Call us.</p></body></html>"


def example():
    with open(EXAMPLE, encoding="utf-8") as fh:
        data = json.load(fh)
    for contact in data["contacts"]:
        if contact.get("email"):
            contact.setdefault("email_status","domain_accepts_email_mailbox_unverified")
    return data


class Audit(unittest.TestCase):
    def test_a_site_with_everything_has_no_gaps(self):
        gaps, title = L.analyze(GOOD, 1.2, "Dentist")
        self.assertEqual(gaps, [])
        self.assertEqual(title, "Good Dental")

    def test_a_bare_dental_site(self):
        gaps, title = L.analyze(BARE, 5.0, "Dentist")
        keys = [g["key"] for g in gaps]
        self.assertEqual(keys[:2], ["no-booking", "not-mobile"])
        self.assertIn("slow", keys)
        self.assertIn("Site loads in 5 s", [g["why"] for g in gaps])
        self.assertNotIn("no-ordering", keys)  # a dentist does not need online ordering

    def test_a_bakery_needs_ordering_not_booking(self):
        keys = [g["key"] for g in L.analyze(BARE, 1.0, "Bakery")[0]]
        self.assertIn("no-ordering", keys)
        self.assertNotIn("no-booking", keys)

    def test_rank(self):
        rows = [{"name": "A", "website": "a"}, {"name": "B", "website": "b"}]
        audits = [{"gaps": [{"key": "no-reviews", "score": 1, "why": "No reviews on site"}]},
                  {"gaps": [{"key": "no-booking", "score": 3, "why": "No online booking"}]}]
        ranked = L.rank(rows, audits)
        self.assertEqual([r["name"] for r in ranked], ["B", "A"])
        self.assertEqual(ranked[0]["why"], "No online booking")

    def test_the_example_csv_reads(self):
        rows = L.read_csv(os.path.join(HERE, "leads.example.csv"))
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0]["who"], "Dana Ortiz")

    def test_blank_website_is_a_valid_lead_for_website_offer(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", delete=False) as fh:
            fh.write("name,type,email,website\n")
            fh.write("Local Business,Shop,hello@example.com,\n")
            path = fh.name
        try:
            rows = L.read_csv(path)
            self.assertEqual(rows[0]["name"], "Local Business")
            self.assertEqual(rows[0]["website"], "")
            result = L.audit(rows[0]["website"], rows[0]["type"])
            self.assertEqual([g["key"] for g in result["gaps"]], ["no-site"])
        finally:
            os.unlink(path)

    def test_failed_website_request_is_not_mislabelled_as_no_site(self):
        with patch.object(L, "fetch", side_effect=urllib.error.URLError("temporary failure")):
            result = L.audit("https://example.com", "Shop")
        self.assertFalse(result["ok"])
        self.assertTrue(result["error"])
        self.assertEqual(result["gaps"], [])
        ranked = L.rank([{"name": "Example Shop", "website": "https://example.com"}], [result])
        self.assertEqual(ranked[0]["score"], 0)
        self.assertIn("manual verification", ranked[0]["why"])


class Outreach(unittest.TestCase):
    def test_add_can_put_a_no_website_lead_on_the_board(self):
        data = example()
        ranked = [{"name": "New Local Shop", "who": "Owner", "email": "owner@example.com",
                   "email_status": "domain_accepts_email_mailbox_unverified",
                   "website": "", "why": "No website found", "gaps": ["no-site"]}]
        added, skipped = L.add_leads(data, ranked, 1, 1500, datetime.date(2026, 12, 9))
        self.assertEqual(len(added), 1)
        self.assertEqual(skipped, [])
        contact = L.P.find(data["contacts"], added[0])
        self.assertIsNone(contact["website"])
        self.assertEqual(L.P.validate(data)[0], [])

    def test_add_skips_suppressed_and_existing(self):
        data = example()
        ranked = [{"name": "Mesa Verde Med Spa", "who": "Elena Ruiz", "email": "elena@mesaverdemedspa.com",
                   "website": "x", "why": "No Google Ads tag on the site", "gaps": ["no-ads"]},
                  {"name": "Harbor Lane Dental", "who": "Dana Ortiz", "email": "dana@harborlanedental.com",
                   "website": "x", "why": "No online booking", "gaps": ["no-booking"]},
                  {"name": "Oak Hill Vet", "who": "Sam Park", "email": "sam@oakhillvet.example",
                   "email_status": "domain_accepts_email_mailbox_unverified",
                   "website": "https://oakhillvet.example", "why": "No online booking", "gaps": ["no-booking"]}]
        added, skipped = L.add_leads(data, ranked, 10, 2500, datetime.date(2026, 10, 30))
        self.assertEqual(added, ["sam-oak-hill-vet"])
        self.assertEqual([w for _, w in skipped], ["on the suppression list", "already on the board"])
        self.assertEqual(L.P.validate(data)[0], [])

    def test_draft_has_the_legal_footer_and_the_gap(self):
        d = L.draft(example(), L.load_openers(), "luis-redbud")
        self.assertEqual(d["gap"], "slow")
        self.assertIn("100 Congress Ave", d["body"])
        self.assertIn('Reply "no thanks"', d["body"])
        self.assertEqual(d["subject"], "Quick idea for Redbud Family Chiropractic")

    def test_no_address_no_email(self):
        data = example()
        data["me"]["address"] = None
        with self.assertRaises(L.ProspectError):
            L.draft(data, L.load_openers(), "luis-redbud")

    def test_never_to_do_not_contact_or_twice(self):
        with self.assertRaises(L.ProspectError):
            L.draft(example(), L.load_openers(), "elena-mesa-verde")
        with self.assertRaises(L.ProspectError):
            L.draft(example(), L.load_openers(), "dana-harbor-lane")

    def test_record_needs_a_yes_and_respects_the_cap(self):
        data = example()
        self.assertFalse(L.record(data, "luis-redbud", "Hi Luis", "sure", "2026-10-30T09:00")[0])
        ok, msg = L.record(data, "luis-redbud", "Hi Luis", "yes", "2026-10-30T09:00", "Quick idea")
        self.assertTrue(ok, msg)
        self.assertEqual(L.P.find(data["deals"], "redbud-speed")["stage"], "contacted")
        self.assertEqual(L.P.validate(data)[0], [])
        busy = example()
        for i in range(L.DAILY_CAP):
            L.P.add_activity(busy, date="2026-10-30T08:%02d" % (i % 60), contact_id="luis-redbud", channel="email",
                             type="opening", direction="out", approval="yes")
        self.assertFalse(L.record(busy, "luis-redbud", "Hi", "yes", "2026-10-30T09:00")[0])


class EmailValidation(unittest.TestCase):
    def setUp(self):
        L.EMAIL_DOMAIN_CACHE.clear()

    def test_email_syntax(self):
        self.assertIsNone(L.email_syntax_error("hello+sales@example.com"))
        self.assertIsNotNone(L.email_syntax_error("not-an-email"))
        self.assertIsNotNone(L.email_syntax_error("hello@localhost"))
        self.assertIsNotNone(L.email_syntax_error("a..b@example.com"))

    def test_mx_domain_is_valid_but_mailbox_is_not_claimed_verified(self):
        with patch.object(L, "_doh_query", return_value={
            "status": "ok", "answers": [{"type": 15, "data": "10 mx.example.com."}]
        }):
            result = L.validate_email_address("Sales@Example.com")
        self.assertEqual(result["email_normalized"], "sales@example.com")
        self.assertEqual(result["email_status"], "domain_accepts_email_mailbox_unverified")
        self.assertIn("individual mailbox is not verified", result["email_reason"])

    def test_nxdomain_is_rejected(self):
        with patch.object(L, "_doh_query", return_value={"status": "nxdomain", "answers": []}):
            result = L.validate_email_address("sales@does-not-exist.example")
        self.assertEqual(result["email_status"], "invalid_domain")

    def test_a_record_fallback_is_accepted_when_no_mx(self):
        def fake_query(domain, record_type, timeout):
            if record_type == "MX":
                return {"status": "ok", "answers": []}
            if record_type == "A":
                return {"status": "ok", "answers": [{"type": 1, "data": "192.0.2.1"}]}
            return {"status": "ok", "answers": []}
        with patch.object(L, "_doh_query", side_effect=fake_query):
            result = L.validate_email_address("sales@example.com")
        self.assertEqual(result["email_status"], "domain_accepts_email_mailbox_unverified")

    def test_dns_failure_is_unknown_not_invalid(self):
        with patch.object(L, "_doh_query", side_effect=OSError("network unavailable")), \
             patch.object(L.socket, "getaddrinfo", side_effect=socket.gaierror("no resolver")):
            result = L.validate_email_address("sales@example.com")
        self.assertEqual(result["email_status"], "unknown")

    def test_add_skips_invalid_and_unknown_email_status(self):
        data = example()
        ranked = [
            {"name": "Bad Domain Shop", "who": "Owner", "email": "owner@bad.example",
             "email_status": "invalid_domain", "email_reason": "No mail route", "website": "https://bad.example"},
            {"name": "Unknown DNS Shop", "who": "Owner", "email": "owner@unknown.example",
             "email_status": "unknown", "website": "https://unknown.example"},
            {"name": "Good Domain Shop", "who": "Owner", "email": "owner@example.com",
             "email_status": "domain_accepts_email_mailbox_unverified", "website": "https://example.com"}
        ]
        added, skipped = L.add_leads(data, ranked, 10, 1000, datetime.date(2026, 12, 9))
        self.assertEqual(len(added), 1)
        self.assertEqual([reason for _, reason in skipped], ["No mail route", "email DNS check inconclusive; verify manually"])
        contact = L.P.find(data["contacts"], added[0])
        self.assertEqual(contact["email_status"], "domain_accepts_email_mailbox_unverified")

    def test_draft_blocks_invalid_or_unknown_email(self):
        data = example()
        contact = L.P.find(data["contacts"], "luis-redbud")
        contact["email_status"] = "invalid_domain"
        with self.assertRaises(L.ProspectError):
            L.draft(data, L.load_openers(), "luis-redbud")

    def test_daily_cap_is_150(self):
        self.assertEqual(L.DAILY_CAP, 150)

    def test_check_send_preflights_approval_and_cap(self):
        data = example()
        self.assertFalse(L.check_send(data, "luis-redbud", "sure", "2026-12-09T09:00")[0])
        ok, message = L.check_send(data, "luis-redbud", "yes", "2026-12-09T09:00")
        self.assertTrue(ok, message)
        self.assertIn("150 used today", message)
        busy = example()
        for i in range(L.DAILY_CAP):
            L.P.add_activity(busy, date="2026-12-09T08:%02d" % (i % 60), contact_id="luis-redbud",
                             channel="email", type="opening", direction="out", approval="yes")
        self.assertFalse(L.check_send(busy, "luis-redbud", "yes", "2026-12-09T09:00")[0])

    def test_check_send_blocks_unvalidated_email(self):
        data = example()
        contact = L.P.find(data["contacts"], "luis-redbud")
        contact["email_status"] = "unknown"
        ok, message = L.check_send(data, "luis-redbud", "yes", "2026-12-09T09:00")
        self.assertFalse(ok)
        self.assertIn("not DNS-validated", message)


if __name__ == "__main__":
    unittest.main()
