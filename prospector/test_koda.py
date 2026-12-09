import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import koda as K
import koda_enrich as E
import leads


DAY = "2026-12-09"


def fake_research(row,config,evidence):
    email = "contato@"+E.site_host(row["website"]) if int(row["source_id"])<=155 else ""
    return dict(row,email=email,emails=[{"email":email,"status":"published","sources":[{"url":row["website"]}]}]
                if email else [], issues=[], score=80, score_reasons=[], priority="alta",
                site_status="observed", opportunities=[{"url":row["website"]}], observed={}, pages=[row["website"]])


class Queue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = K.open_db(self.root/"queue.db")
        self.addCleanup(self.db.close)
        self.cfg = {**K.DEFAULTS,"request_interval":0,"retry_seconds":0}
        self.crm = {"contacts":[],"activities":[]}

    def manifest(self,name,items,nxt=""):
        f = self.root/(name+".json")
        f.write_text(json.dumps({"first":{"items":items,"next_cursor":nxt}}),encoding="utf-8")
        return f

    def company(self,i,**more):
        return {"name":f"Business {i}","source_id":str(i),"website":f"https://company{i}.example",
                "city":"City A" if i%2 else "City B","type":"Clinic" if i%2 else "Store",**more}

    def test_500_unique_multiple_pages_and_real_process_restart_state(self):
        pages = {}
        for start in range(0,520,40):
            key = str(start) if start else "first"
            incoming = [self.company(i) for i in range(start+1,min(start+40,520)+1)]
            if start:
                incoming.insert(0,self.company(1))
            pages[key] = {"items":incoming,"next_cursor":str(start+40) if start+40<520 else ""}
        f=self.root/"pages.json"
        f.write_text(json.dumps(pages),encoding="utf-8")
        self.cfg["searches"]=[{"kind":"pages","path":str(f),"provider":"fixture"}]
        K.enqueue(self.db,self.cfg,self.root)
        with patch.object(E,"research",side_effect=fake_research):
            self.assertEqual(K.work(self.db,{**self.cfg,"max_steps":44},DAY,{}),"step_budget_reached")
        self.assertEqual(len(K.completed(self.db,DAY)),42)
        self.db.close()
        self.db = K.open_db(self.root/"queue.db")
        self.addCleanup(self.db.close)
        K.enqueue(self.db,self.cfg,self.root)
        with patch.object(E,"research",side_effect=fake_research):
            self.assertEqual(K.work(self.db,self.cfg,DAY,{}),"targets_met")
        report=K.dashboard(self.db,DAY,self.crm,{},self.cfg)
        self.assertEqual(report["metrics"]["researched"],500)
        self.assertEqual(report["metrics"]["duplicates"],12)
        self.assertEqual(report["metrics"]["eligible_published"],155)
        self.assertEqual(report["jobs"][0]["pages"],13)
        self.assertEqual(report["rates"]["reply_among_sent"]["fraction"],None)

    def test_interrupt_fetch_rolls_back_and_resumes(self):
        f=self.manifest("one",[self.company(1)])
        self.cfg["searches"]=[{"kind":"pages","path":str(f)}]
        K.enqueue(self.db,self.cfg,self.root)
        original=K.add_business
        def interrupted(*args):
            original(*args)
            raise KeyboardInterrupt
        with patch.object(K,"add_business",side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
            K.fetch_next(self.db,self.cfg,DAY)
        self.assertEqual(self.db.execute("SELECT count(*) FROM businesses").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT pages FROM jobs").fetchone()[0],0)
        self.assertTrue(K.fetch_next(self.db,self.cfg,DAY))
        self.assertEqual(self.db.execute("SELECT count(*) FROM businesses").fetchone()[0],1)

    def test_hard_process_exit_rolls_back_uncommitted_page(self):
        f=self.manifest("one",[self.company(1)])
        self.cfg["searches"]=[{"kind":"pages","path":str(f)}]
        K.enqueue(self.db,self.cfg,self.root)
        code = "import os,sys,koda; db=koda.open_db(sys.argv[1]); original=koda.add_business\n" \
               "def interrupt(*a):\n original(*a)\n os._exit(17)\n" \
               "koda.add_business=interrupt; koda.fetch_next(db,koda.DEFAULTS,'2026-12-09')"
        child = subprocess.run([sys.executable,"-c",code,str(self.root/"queue.db")],
                               cwd=Path(K.__file__).parent,check=False)
        self.assertEqual(child.returncode,17)
        self.assertEqual(self.db.execute("SELECT count(*) FROM businesses").fetchone()[0],0)
        self.assertTrue(K.fetch_next(self.db,self.cfg,DAY))
        self.assertEqual(self.db.execute("SELECT count(*) FROM businesses").fetchone()[0],1)

    def test_more_research_when_publication_goal_is_missing(self):
        f=self.manifest("one",[self.company(1),self.company(2),self.company(3)])
        self.cfg.update(company_target=1,published_target=2,searches=[{"kind":"pages","path":str(f)}])
        K.enqueue(self.db,self.cfg,self.root)
        with patch.object(E,"research",side_effect=fake_research):
            self.assertEqual(K.work(self.db,self.cfg,DAY,{}),"targets_met")
        self.assertEqual(len(K.completed(self.db,DAY)),2)

    def test_repeated_cursor_and_provider_backoff(self):
        source={"kind":"directory","endpoint":"https://directory.example",
                "provider":"fixture","storage_authorized":True}
        self.cfg["searches"]=[dict(source,query="a"),dict(source,query="b")]
        K.enqueue(self.db,self.cfg,self.root)
        with patch.object(K,"page",side_effect=K.ProviderFailure("HTTP 429",True,60)):
            self.assertTrue(K.fetch_next(self.db,self.cfg,DAY))
        self.assertFalse(K.fetch_next(self.db,self.cfg,DAY))
        self.db.execute("UPDATE jobs SET ready=0")
        with patch.object(K,"page",return_value=([],"again")):
            self.assertTrue(K.fetch_next(self.db,self.cfg,DAY))
            self.db.execute("UPDATE jobs SET ready=0")
            self.assertTrue(K.fetch_next(self.db,self.cfg,DAY))
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs WHERE state='error'").fetchone()[0],1)

    def test_overpass_adapter_cursor_and_attribution(self):
        spec={"kind":"overpass","element":"node","tag":"amenity","value":"dentist",
              "bbox":[-24,-47,-23,-46],"endpoint":"https://overpass.example/api/interpreter"}
        payload={"elements":[{"id":101,"tags":{"name":"Dentist A","contact:website":"https://a.example"}},
                             {"id":205,"tags":{"name":"Dentist B"}},
                             {"id":777,"tags":{"name":"Dentist C"}}]}
        with patch.object(K,"api_json",return_value=payload) as request:
            rows,cursor=K.page(spec,"12",2)
        self.assertEqual(cursor,"205")
        self.assertEqual(rows[0]["source_url"],"https://www.openstreetmap.org/node/101")
        self.assertEqual(rows[0]["identity_namespace"],"osm")
        from urllib.parse import parse_qs
        self.assertIn("(if:id()>12);out tags asc 3;",parse_qs(request.call_args.args[2].decode())["data"][0])
        with self.assertRaises(ValueError):
            K.page({**spec,"tag":'"];out;'},cursor,2)

    def test_preflight_draft_digest_quota_and_reply_stop(self):
        row=E.input_row(self.company(1),{})
        with K.transaction(self.db):
            K.add_business(self.db,row,DAY)
        with patch.object(E,"research",side_effect=fake_research):
            K.research_next(self.db,self.cfg,DAY,{})
        message={"business":1,"recipient":"contato@company1.example","subject":"KODA",
                 "body":"Olá! Vi a página da clínica. Posso enviar uma ideia? KODA. Se preferir, peça para não receber novamente.",
                 "source_url":row["website"]}
        draft,=K.prepare(self.db,[message],DAY,self.cfg,self.crm,{})
        self.assertEqual(K.prepare(self.db,[message],DAY,self.cfg,self.crm,{}),[])
        args=(self.db,draft,message,"yes",DAY)
        route={"email_status":"domain_accepts_email_mailbox_unverified","email_reason":"MX"}
        with patch.object(leads,"validate_email_address",return_value=route):
            self.assertFalse(K.preflight(*args,0,10,self.crm,{}))
            changed={**message,"body":"Texto alterado"}
            self.assertFalse(K.preflight(self.db,draft,changed,"yes",DAY,1,10,self.crm,{}))
            reply={message["recipient"]:[{"kind":"reply","date":DAY}]}
            self.assertFalse(K.preflight(*args,1,10,self.crm,reply))
            crm={"activities":[{"type":"opening","direction":"out","date":DAY} for _ in range(150)]}
            self.assertFalse(K.preflight(*args,400,400,crm,{}))
            self.assertTrue(K.preflight(*args,1,10,self.crm,{}))
            self.assertFalse(K.preflight(*args,1,10,self.crm,{}))
        lead_crm={"contacts":[{"id":"prior","company":row["name"],"email":"other@example.com"}],
                  "deals":[{"contact_id":"prior","stage":"contacted"}]}
        report=K.dashboard(self.db,DAY,lead_crm,{},self.cfg)
        self.assertEqual(report["metrics"]["eligible_now"],0)
        self.assertEqual(report["rates"]["prepared_among_qualified"]["fraction"],1)

    def test_duplicate_enrichment_prefers_completed_research_over_pending_row(self):
        first=E.input_row(self.company(1),{})
        second=E.input_row(self.company(2,email="contato@company1.example"),{})
        with K.transaction(self.db):
            K.add_business(self.db,first,DAY)
            K.add_business(self.db,second,DAY)
        with patch.object(E,"research",side_effect=fake_research):
            self.assertTrue(K.research_next(self.db,self.cfg,DAY,{}))
        self.assertEqual(self.db.execute("SELECT state FROM businesses ORDER BY id").fetchall()[0][0],"done")
        self.assertEqual(self.db.execute("SELECT state FROM businesses ORDER BY id").fetchall()[1][0],"duplicate")

    def test_site_publication_mailbox_state_and_business_profiles(self):
        row=E.input_row(self.company(1),{})
        url=row["website"]
        primary="contato@company1.example"
        def crawl(_,observer):
            observer(url,'<a href="https://www.instagram.com/clinica/">Instagram</a>'
                         '<a href="https://wa.me/5511912345678">WhatsApp</a>'
                         '<script type="application/ld+json">{"@type":"Dentist","telephone":"+55 11 91234-5678",'
                         '"founder":{"@type":"Person","name":"Ana Teste"}}</script>')
            return {"pages":[url],"issues":[],"sources":[{"email":primary,"url":url,"placement":"footer"}]}
        route={"email_status":"domain_accepts_email_mailbox_unverified","email_reason":"MX"}
        with patch.object(E.mail,"crawl",side_effect=crawl),patch.object(leads,"validate_email_address",return_value=route):
            outcome=E.research(row,self.cfg,{})
            self.assertEqual(outcome["emails"][0]["status"],"published")
            self.assertEqual(outcome["who"],"Ana Teste")
            self.assertEqual(outcome["instagram"],"https://www.instagram.com/clinica/")
            self.assertEqual(outcome["whatsapp"],"https://wa.me/5511912345678")
            bounce={primary:[{"kind":"bounce","diagnostic":"550 5.1.1 552 5.2.2 Quota exceeded","date":DAY+"T00:00:00+00:00"}]}
            self.assertEqual(E.research(row,self.cfg,bounce)["emails"][0]["status"],"temporary_failure")
