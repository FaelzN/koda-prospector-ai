"""Evidence from official pages, CRM and mailbox history."""
from functools import lru_cache
from html.parser import HTMLParser
import json
import re
from urllib import parse

import email_audit as mail
import koda_discovery as discovery
import koda_hybrid as hybrid
import leads as legacy

FIELDS = ("name","who","title","phone","whatsapp","email","website","instagram","linkedin",
          "address","city","state","type","maps","source_url","source_id","identity_namespace",
          "official_email_url","brand","unit","website_raw","website_reference_kind")
LINK_HOSTS = {"instagram.com","linkedin.com","facebook.com","linktr.ee","sites.google.com",
              "wixsite.com","wordpress.com","blogspot.com","github.io","notion.site"}
BUSINESS_TYPES = {"organization","localbusiness","dentist","medicalclinic","professionalservice",
                  "healthandbeautybusiness","beautysalon","sportsactivitylocation","store","restaurant"}
SAFE_GAPS = {"not-mobile":("Site ou landing page responsiva","Na página consultada, não encontrei a configuração usual de viewport para celular."),
             "no-booking":("Fluxo de agendamento","No trecho consultado, não encontrei um agendamento online explícito."),
             "no-ordering":("Fluxo de pedidos","Na página consultada, não encontrei um fluxo de pedidos online explícito.")}


def site_host(url):
    if not url:
        return ""
    return mail.host_key(url if "://" in url else "https://"+url)


def shared_host(host):
    return any(host == item or host.endswith("."+item) for item in LINK_HOSTS)


def phone_key(phone):
    value = re.sub(r"\D","",phone or "")
    if len(value) in {10,11}:
        value = "55"+value
    return value if 10<=len(value)<=15 else ""


def input_row(raw, spec):
    row = {k:str(raw.get(k) or "").strip() for k in (*FIELDS, "legal_name", "cnpj")}
    for key in ("city","state","type"):
        row[key] = row[key] or str(spec.get(key,""))
    row["identity_namespace"] = row["identity_namespace"] or spec.get("provider","")
    row["source_url"] = row["source_url"] or spec.get("source_url","")
    row["website_raw"] = row["website"]
    link_type, normalized = discovery.url_kind(row["website"])
    row["website_reference_kind"] = link_type
    row["website"] = normalized if link_type == "candidate" else ""
    if link_type=="map" and not row["maps"]:
        row["maps"]=normalized
    if link_type=="social" and not row["instagram"] and site_host(normalized)=="instagram.com":
        row["instagram"]=normalized
    if spec.get("fields_trusted") is not True:
        for key in ("who","title","official_email_url"):
            row[key] = ""
    return row


def linked_channel(value, base):
    try:
        url = parse.urljoin(base, value)
        info = parse.urlsplit(url)
    except ValueError:
        return "", ""
    host = mail.host_key(url)
    path = info.path.strip("/")
    if info.scheme == "tel" and phone_key(info.path):
        return "phone", "+"+phone_key(info.path)
    if info.scheme != "https":
        return "", ""
    if host in {"wa.me","api.whatsapp.com","web.whatsapp.com"}:
        number = phone_key(path if host=="wa.me" else parse.parse_qs(info.query).get("phone",[""])[0])
        if number:
            return "whatsapp", "https://wa.me/"+number
    if host == "instagram.com" and re.fullmatch(r"[\w.]{1,30}",path) and path not in {"accounts","explore","reel","p","share","stories","direct"}:
        return "instagram", "https://www.instagram.com/"+path+"/"
    if host == "linkedin.com" and re.fullmatch(r"(?:company|showcase)/[\w-]+",path):
        return "linkedin", "https://www.linkedin.com/"+path+"/"
    if (host == "maps.app.goo.gl" or (host == "google.com" and info.path.startswith("/maps"))):
        return "maps", url
    return "", ""


class Signals(HTMLParser):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.values = {}
        self.structured = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "a" and attr.get("href"):
            key,value = linked_channel(attr["href"],self.base)
            if key:
                self.values.setdefault(key,value)
        if tag == "script" and attr.get("type","").lower() == "application/ld+json":
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag=="script" and self.current is not None:
            try:
                self.structured.append(json.loads("".join(self.current)))
            except (ValueError,RecursionError):
                pass
            self.current = None


def entities(data):
    stack = [data]
    while stack:
        entry = stack.pop()
        if isinstance(entry,list):
            stack.extend(reversed(entry))
        elif isinstance(entry,dict):
            yield entry
            stack.append(entry.get("@graph"))


def structured_signals(parser):
    for record in entities(parser.structured):
        types = record.get("@type",[])
        values = [types] if isinstance(types,str) else types if isinstance(types,list) else []
        if not BUSINESS_TYPES.intersection(str(x).lower() for x in values):
            continue
        if isinstance(record.get("telephone"),str) and phone_key(record["telephone"]):
            parser.values.setdefault("phone", "+"+phone_key(record["telephone"]))
        address = record.get("address")
        if isinstance(address,dict):
            for key, schema in (("address","streetAddress"),("city","addressLocality"),("state","addressRegion")):
                if isinstance(address.get(schema),str) and address[schema].strip():
                    parser.values.setdefault(key,address[schema].strip())
        founder = record.get("founder")
        if isinstance(founder,dict) and founder.get("@type") == "Person" and isinstance(founder.get("name"),str):
            parser.values.setdefault("who",founder["name"])
            parser.values.setdefault("title",str(founder.get("jobTitle") or "Fundador(a)"))
        socials = record.get("sameAs",[])
        for link in socials if isinstance(socials,list) else [socials]:
            if isinstance(link,str):
                key,value = linked_channel(link,parser.base)
                if key:
                    parser.values.setdefault(key,value)


@lru_cache(maxsize=4096)
def domain_posture(domain):
    try:
        response = legacy._doh_query("_dmarc."+domain,"TXT")
        policy = next((a["data"] for a in response["answers"] if a["type"]==16 and
                       str(a["data"]).strip('"').startswith("v=DMARC1")),None)
        match = re.search(r"\bp=(none|quarantine|reject)\b",policy or "",re.I)
        return {"dmarc":match.group(1) if match else "not_observed","reputation":None}
    except (ValueError,OSError):
        return {"dmarc":"unknown","reputation":None}


def research(row, config, events):
    observed = {}
    homepage = []
    def inspect(url, content):
        if not homepage:
            homepage.append((url,content))
        parser = Signals(url)
        parser.feed(content)
        structured_signals(parser)
        for key,value in parser.values.items():
            observed.setdefault(key,{"value":value,"url":url})
    finding=None
    if "discovery" in config:
        resolver = hybrid.resolve if config["discovery"].get("strategy", "phase2") == "hybrid" else discovery.resolve
        finding,site,pages = resolver(dict(row,website=row.get("website_raw") or row["website"]),
                                                config["discovery"],config.get("_crawl",mail.crawl))
        row=dict(row,website=finding["official_source"]["url"] if finding["official_source"] else "")
        for url,content in pages:
            inspect(url,content)
    else:
        site = mail.crawl(row["website"],observer=inspect)
    result = dict(row, field_sources={key:row["source_url"] for key in FIELDS
                                      if row.get(key) and row["source_url"]}, observed=observed)
    if finding:
        result["site_discovery"]=finding
        if row.get("source_id"):
            result["business_id"] = ":".join(filter(None, (row.get("identity_namespace"), row["source_id"])))
        result["candidate_contacts"] = finding.get("contact_candidates", [])
        if finding["official_source"]:
            result["field_sources"]["website"]=finding["official_source"].get("source_url") or row["website"]
    result["network_key"]=mail.company_key(row.get("brand") or "") or site_host(row["website"])
    for key,item in observed.items():
        if not result.get(key) or key in {"who","title"}:
            result[key] = item["value"]
            result["field_sources"][key] = item["url"]
    result["address_normalized"]=discovery.address(result["address"])
    if not result["maps"] and result["name"] and result["city"]:
        result["maps"] = "https://www.google.com/maps/search/?"+parse.urlencode(
            {"api":1,"query":f'{result["name"]}, {result["city"]} {result["state"]}'})
        result["maps_kind"] = "search"
    addresses = {}
    for source in site["sources"]:
        address = source["email"]
        if mail.plausible_business_source(address,source["url"],row["name"],row.get("email")):
            addresses.setdefault(mail.address_key(address),{"email":address,"sources":[]})["sources"].append(source)
    if row["email"]:
        addresses.setdefault(mail.address_key(row["email"]),{"email":row["email"],"sources":[]})
        published = row.get("official_email_url")
        same_site = published and site_host(published) and site_host(published)==site_host(row["website"])
        same_profile = published and any(url and published.rstrip("/")==url.rstrip("/")
                                         for url in (row["instagram"],row["linkedin"]))
        if published and parse.urlsplit(published).scheme=="https" and (same_site or same_profile):
            addresses[mail.address_key(row["email"])]["sources"].append(
                {"email":row["email"],"url":published,"placement":"reviewed_official_page"})
    for key,item in addresses.items():
        events_for_address = events.get(key,[])
        status,reason,checked,dns = mail.assess(item["email"],events_for_address,legacy.validate_email_address)
        route = dns == "domain_accepts_email_mailbox_unverified" and "resolves locally" not in reason
        status = mail.publication_status(status,reason,dns,bool(item["sources"]),events_for_address)
        item.update(status=status,reason=reason,checked_at=checked,dns=dns,events=events_for_address)
        item["quality"] = {"published": bool(item["sources"]), "dns_route": route,
                           "mailbox_confirmed": status == "verified", "definitive_failure": status == "invalid"}
        if config.get("check_dmarc") and route:
            item.update(domain_posture(item["email"].rsplit("@",1)[-1]))
    result["emails"] = sorted(addresses.values(),key=lambda x:(x["status"] not in {"verified","published"},
        not mail.ROLE.search(x["email"].split("@")[0]),x["email"]))
    result["email"] = next((x["email"] for x in result["emails"] if x["status"] in {"verified","published"}),row["email"])
    result["pages"],result["issues"] = site["pages"],site["issues"]
    result["opportunities"] = []
    if homepage:
        url,content = homepage[0]
        for gap in legacy.analyze(content,0,result["type"])[0]:
            if gap["key"]=="no-booking" and re.search(r"agend[ea]|marque sua consulta|marcar consulta",content,re.I):
                continue
            if gap["key"]=="no-ordering" and re.search(r"fa[çc]a seu pedido|pedir online|pedir agora",content,re.I):
                continue
            if gap["key"] in SAFE_GAPS:
                service,fact = SAFE_GAPS[gap["key"]]
                result["opportunities"].append({"service":service,"observation":fact,"url":url})
        if "whatsapp" in observed:
            result["opportunities"].append({
                "service":"Campanha local com medição de conversas",
                "observation":"O site publica atendimento pelo WhatsApp. Uma campanha pode medir conversas originadas por anúncios.",
                "url":observed["whatsapp"]["url"]})
    result["site_status"] = "observed" if homepage else finding["status"] if finding else "unavailable" if row["website"] else "not_found"
    result["manual_review"] = ("Confirmar se existe site oficial antes de propor um site."
                               if result["site_status"] in {"not_found","unconfirmed","inconclusive","manual_review","rejected","search_pending","unavailable"} else "")
    if result["site_status"]=="no_site_confirmed":
        absence=finding["absence"]
        result["opportunities"].append({"service":"Criação de site pela KODA",
          "observation":absence["quote"],"url":absence["source_url"]})
    result["score_reasons"] = score(result,config)
    result["score"] = sum(item["points"] for item in result["score_reasons"])
    result["priority"] = "alta" if result["score"]>=80 else "média" if result["score"]>=60 else "baixa" if result["score"]>=40 else "não priorizar"
    return result


def score(row, config):
    ready = any(e["status"] in {"published","verified"} for e in row["emails"])
    segments = set(mail.company_key(s) for s in config["priority_segments"])
    segment = mail.company_key(row["type"])
    pref = segment in segments
    invest = config["investment_signals"].get(row.get("source_id"),{})
    signals = bool(invest.get("source") and invest.get("observation"))
    verified_social = row["observed"].get("instagram")
    review = config.get("instagram_reviews",{}).get(row.get("source_id"),{})
    editorial = (verified_social and review.get("url")==verified_social["value"]
                 and review.get("observation") and type(review.get("points")) is int
                 and 0<=review["points"]<=10)
    return [
        {"factor":"Contato comercial","points":25 if ready else 12 if row["whatsapp"] or row["phone"] else 0,
         "evidence":"E-mail elegível ou canal público encontrado" if ready or row["whatsapp"] or row["phone"] else "Canal pendente"},
        {"factor":"Oportunidade no site","points":25 if row["opportunities"] else 10 if row["pages"] else 0,
         "evidence":row["opportunities"][0]["observation"] if row["opportunities"] else row["site_status"]},
        {"factor":"Aderência do segmento","points":15 if pref else 8 if segment else 0,
         "evidence":row["type"] or "Segmento pendente"},
        {"factor":"Instagram comercial","points":review["points"] if editorial else 5 if verified_social else 2 if row["instagram"] else 0,
         "evidence":f'{review["observation"]} ({review["url"]})' if editorial else
                    "Perfil associado pelo site. Qualidade editorial pendente." if verified_social else "Sem vínculo confirmado no site"},
        {"factor":"Decisor","points":10 if row["who"] and row["title"] and row["field_sources"].get("who") else 0,
         "evidence":row["title"] if row["who"] else "Decisor pendente"},
        {"factor":"Sinal comercial de investimento","points":15 if signals else 0,
         "evidence":f'{invest["observation"]} ({invest["source"]})' if signals else "Sem evidência pública; orçamento desconhecido"},
    ]
