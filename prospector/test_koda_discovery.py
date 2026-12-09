import unittest
from unittest.mock import Mock,patch
import koda
import koda_discovery as D


class Discovery(unittest.TestCase):
    row={"name":"Árvore Clara Odontologia","city":"Curitiba","address":"Av. Paraná, 53",
         "phone":"(41) 3344-2211","website":"https://maps.app.goo.gl/abc","source_url":"https://www.openstreetmap.org/node/12"}

    def test_link_categories_and_normalization(self):
        self.assertEqual(D.url_kind("https://maps.app.goo.gl/abc")[0],"map")
        self.assertEqual(D.url_kind("https://www.google.com.br/maps/place/a")[0],"map")
        self.assertEqual(D.url_kind("www.instagram.com/clinica")[0],"social")
        self.assertEqual(D.url_kind("doctoralia.com.br/clinicas/a")[0],"directory")
        self.assertEqual(D.url_kind("mailto:example@site.test")[0],"invalid")
        self.assertEqual(D.normalized_url("HTTPS://SITE.COM.br./contato?utm_source=x&setor=y#top"),"https://site.com.br/contato?setor=y")
        self.assertEqual(D.address("Av. Paraná, 53"),D.address("Avenida Parana 53"))

    def test_map_is_never_crawled_and_absence_is_not_inferred(self):
        crawler=Mock()
        evidence,site,_=D.resolve(self.row,{"candidates":{self.row["name"]:{"searched":True}}},crawler)
        self.assertEqual(evidence["status"],"not_found")
        self.assertEqual(evidence["outcomes"][0]["kind"],"map")
        crawler.assert_not_called()
        self.assertEqual(site["sources"],[])

    def test_conflicting_site_candidate_discarded(self):
        def crawl(url,observer):
            body="<title>Vida Forte Odontologia</title><h1>Vida Forte</h1><p>Curitiba</p>"
            observer(url,body)
            return {"pages":[url],"issues":[],"sources":[{"email":"contato@vidaforte.test","url":url}]}
        settings={"candidates":{self.row["name"]:{"searched":True,"results":[{"url":"https://arvoreclara.test"}]}}}
        evidence,result,_=D.resolve(self.row,settings,crawl)
        self.assertEqual(evidence["status"],"unconfirmed")
        self.assertEqual(result["sources"],[])
        self.assertEqual(evidence["metrics"]["pages_read"],1)

    def test_unknown_directory_with_copied_brand_and_address_is_not_crawled(self):
        settings={"candidates":{self.row["name"]:{"searched":True,
                   "results":[{"url":"https://diretorio-generico.test/arvoreclara"}]}}}
        crawl=Mock()
        evidence,site,_=D.resolve(self.row,settings,crawl)
        self.assertEqual(evidence["outcomes"][-1]["status"],"weak_affiliation")
        self.assertEqual(site["sources"],[])
        crawl.assert_not_called()

    def test_unit_query_parameters_survive_contact_fetch_normalization(self):
        self.assertEqual(D.mail.clean_url("https://arvoreclara.test/contato?unidade=2&utm_source=x#top"),
                         "https://arvoreclara.test/contato?unidade=2")
        self.assertEqual(D.mail.clean_url("https://arvoreclara.test/a-clínica"),
                         "https://arvoreclara.test/a-cl%C3%ADnica")

    def test_first_party_contact_and_metrics(self):
        url="https://arvoreclara.test/contato"
        def crawl(site,observer):
            content="<title>Árvore Clara Odontologia</title><footer>Av. Paraná, 53 Curitiba</footer>"
            observer(site,content)
            return {"pages":[site],"pages_attempted":2,"issues":["other: HTTP Error 404"],
                    "sources":[{"email":"contato@arvoreclara.test","url":site}]}
        settings={"candidates":{self.row["name"]:{"searched":True,"results":[{"url":url}]}}}
        evidence,site,_=D.resolve(self.row,settings,crawl)
        self.assertEqual(evidence["status"],"confirmed")
        self.assertEqual(site["sources"][0]["url"],url)
        self.assertEqual(evidence["metrics"]["pages_attempted"],2)
        self.assertEqual(evidence["metrics"]["invalid_links"],1)
        self.assertIn("endereço",evidence["official_source"]["signals"])

    def test_reviewed_official_page_uses_matching_identity_and_excludes_specialty_inbox(self):
        url="https://dominio-da-marca.test/contato"
        def crawl(site,observer):
            observer(site,"<title>Bem-vindo</title>")
            return {"pages":[site],"issues":[],"sources":[]}
        claim={"url":url,"source_url":"https://conselho.test/ficha","first_party_attested":True,
               "reviewed_contact":{"url":url,"phone":self.row["phone"],"email":"contato@dominio-da-marca.test"}}
        settings={"candidates":{self.row["name"]:{"searched":True,"results":[claim]}}}
        evidence,site,_=D.resolve(self.row,settings,crawl)
        self.assertEqual(evidence["status"],"confirmed")
        self.assertEqual(site["sources"][0]["placement"],"reviewed_official_page")
        claim["reviewed_contact"]["email"]="ouvidoria@dominio-da-marca.test"
        self.assertEqual(D.resolve(self.row,settings,crawl)[1]["sources"],[])
        claim["reviewed_contact"]["phone"]="1130000000"
        self.assertEqual(D.resolve(self.row,settings,crawl)[0]["status"],"unconfirmed")

    def test_documented_absence_is_distinct(self):
        settings={"candidates":{self.row["name"]:{"searched":True,"absence":{
            "source_url":"https://www.instagram.com/arvoreclara/","official_profile_verified":True,
            "quote":"Ainda não possuímos site oficial."}}}}
        evidence,_,_=D.resolve(self.row,settings,Mock())
        self.assertEqual(evidence["status"],"no_site_confirmed")
        settings["candidates"][self.row["name"]]["absence"]["official_profile_verified"]=False
        evidence,_,_=D.resolve(self.row,settings,Mock())
        self.assertEqual(evidence["status"],"not_found")

    def test_branches_keep_address_identity_instead_of_shared_email(self):
        a=dict(self.row,website="https://rede.test",name="Rede Clara",unit="Centro",email="contato@rede.test")
        b=dict(a,unit="Norte",address="Rua Mato Grosso 180")
        alias=dict(a,address="Avenida Parana 53")
        self.assertFalse(set(koda.keys(a)) & set(koda.keys(b)))
        self.assertEqual(set(koda.keys(a)),set(koda.keys(alias)))
        self.assertTrue(set(koda.keys(a)) & set(koda.keys(dict(alias,unit=""))))
        self.assertTrue(set(koda.campaign_keys(a)) & set(koda.campaign_keys(b)))

    def test_authorized_search_called_when_catalog_is_missing(self):
        with patch.object(D,"provider_candidates",return_value=[]) as search:
            evidence,_,_=D.resolve(self.row,{"endpoint":"https://licensed.test/search"},Mock())
        self.assertTrue(evidence["searched"])
        search.assert_called_once()
