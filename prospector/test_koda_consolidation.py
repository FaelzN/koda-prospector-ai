import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import koda_cache
import koda_selective


class ConsolidationTests(unittest.TestCase):
    def test_reuse_across_instances_refresh_and_controls(self):
        with TemporaryDirectory() as tmp, patch("email_audit.retrieve") as fetch:
            path=Path(tmp)/"evidence.sqlite"
            final="https://clinic.example/contato"
            fetch.return_value=(final,"Original")
            self.assertEqual(koda_cache.EvidenceCache(path).fetch(final,"clinic.example",lambda _:True,lambda:None)[1],"Original")
            reuse=koda_cache.EvidenceCache(path)
            self.assertEqual(reuse.fetch(final+"?utm_source=testing","clinic.example",lambda _:True,lambda:None)[1],"Original")
            self.assertEqual(reuse.hits,1)
            fetch.assert_called_once()
            with self.assertRaises(ValueError):
                reuse.fetch(final,"clinic.example",lambda _:False,lambda:None)
            fetch.return_value=(final,"Atualizado")
            koda_cache.EvidenceCache(path, refresh=True).fetch(final,"clinic.example",lambda _:True,lambda:None)
            self.assertEqual(koda_cache.EvidenceCache(path).fetch(final,"clinic.example",lambda _:True,lambda:None)[1],"Atualizado")
            with closing(sqlite3.connect(path)) as db:
                with db:
                    db.execute("UPDATE evidence SET fetched=0")
            fetch.return_value=(final,"Renovado após expirar")
            self.assertEqual(koda_cache.EvidenceCache(path,ttl=10).fetch(final,"clinic.example",lambda _:True,lambda:None)[1],"Renovado após expirar")

    def test_review_prioritizes_only_candidates_with_evidence(self):
        lead={"name":"Consultório Flores","phone":"(11) 3222-1111","address":"Rua das Flores 10",
              "site_discovery":{"status":"unconfirmed","outcomes":[{"status":"unconfirmed",
                  "url":"https://flores.example","pages":["https://flores.example/contato"]}]}}
        self.assertIsNotNone(koda_selective.select(lead))
        self.assertIsNone(koda_selective.select(dict(lead,phone="",address="")))
        self.assertIsNone(koda_selective.select(dict(lead,site_discovery={"status":"confirmed"})))
        def crawl(url, observer):
            observer(url,"<title>Consultório Flores</title><p>Rua das Flores 10 (11) 3222-1111</p>")
            return {"pages":[url],"issues":[],"sources":[]}
        self.assertEqual(koda_selective.review(lead,crawl,{})["status"],"confirmed")

    def test_unreadable_site_does_not_get_confirmed(self):
        lead={"name":"Flores","phone":"(11) 3222-1111","address":"Rua das Flores 10",
              "site_discovery":{"status":"unconfirmed","outcomes":[{"status":"unconfirmed",
                   "url":"https://flores.example","pages":["https://flores.example/contato"]}]}}
        def crawl(url,observer):
            return {"pages":[],"issues":["timeout"],"sources":[]}
        self.assertEqual(koda_selective.review(lead,crawl,{})["status"],"inconclusive")
