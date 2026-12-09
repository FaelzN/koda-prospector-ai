import unittest

import koda_hybrid as hybrid


class HybridTests(unittest.TestCase):
    def setUp(self):
        hybrid.CACHE.clear()
        self.calls = []
        self.row = {"name":"Clínica Flores", "phone":"(11) 3010-1010", "city":"São Paulo",
                    "address":"Rua das Flores, 10", "website":"", "source_id":"01", "identity_namespace":"test"}
        self.settings = {"cache_seconds":900, "max_candidates":2, "candidates":{"test:01":{"searched":True,"results":[]}}}

    def add(self,*urls):
        self.settings["candidates"]["test:01"]["results"].extend(
            {"url":url,"source_url":"https://catalog.example/business/01","origin":"public_search"} for url in urls)

    def crawl(self,url,observer):
        self.calls.append(url)
        if "offline" in url:
            return {"pages":[],"sources":[],"issues":["timeout"]}
        text = "<h1>Clínica Flores</h1><p>Rua das Flores 10 (11) 3010-1010</p>" if "flores" in url else "<h1>Outra clínica</h1>"
        observer(url,text)
        return {"pages":[url],"sources":[{"email":"contato@example.com","url":url}],"issues":[]}

    def test_directory_cannot_become_official(self):
        self.add("https://vejasp.abril.com.br/company","https://flores.example")
        result,site,_=hybrid.resolve(self.row,self.settings,self.crawl)
        self.assertEqual(result["status"],"confirmed")
        self.assertEqual(result["official_source"]["url"],"https://flores.example/")
        self.assertIn("rejected",{x["status"] for x in result["outcomes"]})
        self.assertEqual(len(self.calls),1)
        self.assertEqual(site["sources"][0]["email"],"contato@example.com")

    def test_pending_email_does_not_enter_official_sources(self):
        self.add("https://unknown.example")
        result,site,_=hybrid.resolve(self.row,self.settings,self.crawl)
        self.assertEqual(result["status"],"inconclusive")
        self.assertEqual(result["contact_candidates"][0]["affiliation"],"inconclusive")
        self.assertEqual(site["sources"],[])

    def test_budget_and_domain_deduplication(self):
        self.add("https://offline.example", "https://www.offline.example/pages", "https://other.example", "https://more.example")
        result,_,_=hybrid.resolve(self.row,self.settings,self.crawl)
        self.assertEqual(len(self.calls),2)
        self.assertEqual({c["status"] for c in result["outcomes"]},{"inconclusive","manual_review","unavailable"})
        self.assertEqual(len(next(c for c in result["outcomes"] if c["status"]=="unavailable")["origins"]),2)

    def test_cached_html_is_rechecked_for_each_business(self):
        self.add("https://flores.example/?utm_medium=test")
        first,_,_=hybrid.resolve(self.row,self.settings,self.crawl)
        second,_,_=hybrid.resolve(dict(self.row,name="Consultório Verde"),self.settings,self.crawl)
        self.assertEqual(first["status"],"confirmed")
        self.assertEqual(second["status"],"inconclusive")
        self.assertEqual(second["metrics"]["cache_hits"],1)
        self.assertEqual(len(self.calls),1)

    def test_empty_search_yields_not_found(self):
        result,_,_=hybrid.resolve(self.row,self.settings,self.crawl)
        self.assertEqual(result["status"],"not_found")


if __name__=="__main__":
    unittest.main()
