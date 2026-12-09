import unittest
from unittest.mock import patch

import email_audit as A
import leads as L


def route(address):
    return {"email_normalized": address, "email_status": "domain_accepts_email_mailbox_unverified",
            "email_reason": "MX only"}


class PublicAudit(unittest.TestCase):
    def test_footer_contact_and_institutional_links(self):
        page = """<script>noise@clinic.test</script><footer>contato@clinic.test
        <a href='mailto:comercial%40clinic.test?subject=Hi'>Comercial</a>
        dpo@clinic.test</footer><form>nome@email.com</form><a href='/x#loc'>Fale conosco</a>
        <a href='/lentes-de-contato-dental'>Lentes de contato dental</a>
        <a href='/sobre'>Equipe</a><a href='https://other.test/contato'>Contato</a>"""
        emails, links = A.extract(page, "https://clinic.test/")
        self.assertEqual(emails, [("comercial@clinic.test", "mailto"), ("contato@clinic.test", "footer")])
        self.assertEqual(links, {"https://clinic.test/x": 0, "https://clinic.test/sobre": 1})

    def test_robots_prevents_fetch_and_other_site_rejected(self):
        requested = []
        def retrieve(url, host, rules, pace, html_only=True):
            if not rules(url):
                raise ValueError("Disallowed by robots.txt")
            requested.append(url)
            if url.endswith("/robots.txt"):
                return url, "User-agent: *\nDisallow: /private"
            return url, '<a href="/private">Contato</a>'
        with patch.object(A, "retrieve", side_effect=retrieve):
            result = A.crawl("https://clinic.test/")
        self.assertEqual(requested, ["https://clinic.test/robots.txt", "https://clinic.test/"])
        self.assertIn("Disallowed", result["issues"][0])
        with self.assertRaises(ValueError):
            A.public_url("https://other.test/contact", "clinic.test")

    def test_full_diagnostic_and_other_failures(self):
        for diagnostic, expected in (
            ("550 5.1.1 rejected: 552 5.2.2 Quota exceeded", "temporary_failure"),
            ("550 5.1.1 User unknown", "invalid"),
            ("connection timed out", "temporary_failure"),
            ("451 4.4.1 try again", "temporary_failure"),
            ("554 5.7.1 Relay access denied", "inconclusive"),
            ("550 message rejected", "inconclusive"),
            ("DNS MX responded NXDOMAIN", "invalid"),
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertEqual(A.delivery({"kind": "bounce", "diagnostic": diagnostic})[0], expected)

    def test_mail_route_is_not_mailbox_evidence_and_later_event_wins(self):
        address = "contato@clinic.test"
        events = [{"kind":"reply","date":"2026-12-03T10:00:00-03:00"},
                  {"kind":"bounce","date":"2026-12-03T14:01:00+00:00","diagnostic":"550 5.1.1 User unknown"}]
        self.assertEqual(A.assess(address, [], route)[0], "inconclusive")
        self.assertEqual(A.assess(address, events[:1], route)[0], "verified")
        self.assertEqual(A.assess(address, events, route)[0], "invalid")

    def test_aliases_keep_sources_without_reopening_campaign(self):
        rows = [{"name":"Clínica","website":"https://clinic.test/","email":"Clinic.Name@gmail.com"}]
        crm = {"contacts":[{"id":"c","company":"Clínica","website":"https://clinic.test/"}],
               "deals":[{"contact_id":"c","stage":"contacted"}]}
        site = {"pages":["https://clinic.test/"],"issues":[],"sources":[
            {"email":"clinicname+recepcao@gmail.com","url":"https://clinic.test/","placement":"footer"},
            {"email":"contato@agency.test","url":"https://clinic.test/","placement":"footer"}]}
        evidence = [{"email":"clinicname@gmail.com","kind":"sent","date":"2026-12-03T12:00:00+00:00"}]
        with patch.object(A, "crawl", return_value=site):
            report = A.run(rows, crm, evidence, {}, {"clinicname@gmail.com"}, route)
        self.assertEqual(report["public_found"], 1)
        row, = report["addresses"]
        self.assertEqual(len(row["sources"]), 2)
        self.assertTrue(row["already_sent"] and row["business_already_contacted"] and row["previously_found"])
        with patch.object(L, "validate_email_address", side_effect=route):
            result, = L.validate_emails(rows, wait=0, audit_report=report)
        self.assertEqual(result["email_campaign_hold"], "yes")
        self.assertEqual(result["email_sources"], "https://clinic.test/")

    def test_preflight_respects_provider_and_can_only_lower_cap(self):
        data = {"contacts":[{"id":"a","name":"Clinic","email":"contato@clinic.test",
                             "email_status":"verified"}],"suppression":[],"activities":[]}
        args = (data,"a","yes","2026-12-09T09:00")
        self.assertFalse(L.check_send(*args, provider_remaining=0)[0])
        self.assertFalse(L.check_send(*args, daily_limit=0)[0])
        self.assertIn("150", L.check_send(*args, daily_limit=400)[1])
