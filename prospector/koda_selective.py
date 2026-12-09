"""Revisão seletiva. Reusa HTML, nunca decisões de outra empresa."""
import re
import email_audit as mail
import koda_discovery as discovery
import leads


def select(lead):
    finding = lead.get("site_discovery") or {}
    if finding.get("status") in {"confirmed","no_site_confirmed"}:
        return None
    weak = None
    for option in finding.get("outcomes", []):
        if option.get("status") == "weak_affiliation" and lead.get("address") and lead.get("phone"):
            weak = weak or option
        if option.get("status") not in {"unconfirmed","inconclusive"} or not option.get("pages"):
            continue
        if not (lead.get("phone") or lead.get("address")):
            continue
        return option
    return weak


def review(lead, crawl, evidence):
    candidate = select(lead)
    if not candidate:
        return None
    docs = []
    def observe(url, html):
        parser = discovery.Headings()
        parser.feed(html)
        docs.append(parser)
    site = crawl(candidate["url"], observer=observe)
    body = " ".join(part for p in docs for part in p.text)
    title = discovery.fold(" ".join(part for p in docs for part in p.labels))
    signals = []
    addr = discovery.address(lead.get("address"))
    address_match = len(addr.split()) >= 3 and bool(re.search(r"\b\d+\b", addr)) and f" {addr} " in f" {discovery.address(body)} "
    phone = discovery.phone(lead.get("phone"))
    visible_phones = re.findall(r"(?:\+?55[\s.-]*)?\(?\d{2}\)?[\s.-]*\d{4,5}[\s.-]*\d{4}",body)
    phone_match = bool(phone and phone in {discovery.phone(x) for x in visible_phones+[x for p in docs for x in p.tels]})
    tokens = discovery.name_tokens(lead["name"])
    brand = any(len(x)>=4 and x in title.split() for x in tokens)
    if address_match:
        signals.append("logradouro e número coincidem")
    if phone_match:
        signals.append("telefone coincide")
    if brand:
        signals.append("marca no título")
    incompatible = bool(re.search(r"domain (?:for sale|is parked)|dominio a venda|sedo domain parking",title))
    confirmed = (address_match and phone_match) or (brand and (address_match or phone_match))
    status = "incompatible" if incompatible else "confirmed" if confirmed else "inconclusive"
    if incompatible:
        signals = ["domínio estacionado ou anunciado para venda"]
    published = []
    for source in site["sources"]:
        email = source["email"]
        if not mail.plausible_business_source(email,source["url"],lead["name"],lead.get("email")):
            continue
        publish = {"email":email,"url":source["url"],"published_on_candidate":True}
        if confirmed and not incompatible:
            delivery, reason, checked, dns = mail.assess(email,evidence.get(mail.address_key(email),[]),leads.validate_email_address)
            publish.update(delivery=delivery, reason=reason, checked_at=checked, dns=dns)
        published.append(publish)
    return {"status":status,"candidate":candidate["url"],"evidence":signals,"pages":site["pages"],
            "issues":site["issues"],"contacts":list({(mail.address_key(x["email"]),x["url"]):x for x in published}.values()),
            "checked_at":mail.clock()}
