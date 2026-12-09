"""High-coverage discovery, corroboration and review for the KODA queue."""
from collections import OrderedDict
from datetime import datetime, timezone
import re
import time

import email_audit as mail
import koda_discovery as discovery

discovery.DIRECTORY.update({"vejasp.abril.com.br", "dentmap.vercel.app", "assistenciamedica.com.br"})
CACHE = OrderedDict()
PARKED = re.compile(r"domain (?:for sale|is parked)|dominio (?:a venda|expirado)|sedo domain parking")
LEGAL_ID = re.compile(r"(?:\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\b\d{14}\b)")


def scan(url, crawl, settings):
    now = time.monotonic()
    cached = CACHE.get(url)
    if cached and now - cached[0] < settings.get("cache_seconds", 900):
        CACHE.move_to_end(url)
        return cached[1], cached[2], True
    pages = []
    site = crawl(url, observer=lambda source, html: pages.append((source, html)))
    if site["pages"] and settings.get("cache_seconds", 900):
        CACHE[url] = (now, site, pages)
        while len(CACHE) > 64:
            CACHE.popitem(last=False)
    return site, pages, False


def candidates_for(row, settings):
    kind, initial = discovery.url_kind(row.get("website"))
    key = f'{row.get("identity_namespace", "")}:{row.get("source_id", "")}'
    entry = settings.get("candidates", {}).get(key) or settings.get("candidates", {}).get(row["name"], {})
    items = [{"url": initial or row.get("website"), "origin": "catalog", "source_url": row.get("source_url")}] if kind != "missing" else []
    items.extend(x for x in entry.get("results", []) if isinstance(x, dict))
    return entry, items


def verify(row, target, item, pages):
    documents = []
    for _, html in pages:
        doc = discovery.Headings()
        doc.feed(html)
        documents.append(doc)
    titles = discovery.fold(" ".join(label for doc in documents for label in doc.labels))
    if PARKED.search(titles):
        return "rejected", ["Página de estacionamento ou venda de domínio"]
    reasons = discovery.corroboration(row, target, documents, item["origin"] == "catalog")
    legal = row.get("legal_name")
    if not reasons and legal:
        reasons = discovery.corroboration(dict(row, name=legal), target, documents, False)
    if not reasons and row.get("cnpj"):
        tax_id = re.sub(r"\D", "", row["cnpj"])
        published = {re.sub(r"\D", "", value) for doc in documents for value in LEGAL_ID.findall(" ".join(doc.text))}
        if len(tax_id) == 14 and tax_id in published:
            reasons = ["CNPJ do cadastro publicado no site"]
    if not reasons:
        # Catalog and domain spelling alone are related signals. Require a
        # matching contact, municipality with brand, or documented legal identity.
        return "inconclusive", ["Vínculo insuficiente nas páginas consultadas"]
    if reasons == ["domínio do cadastro", "marca no título", "marca no domínio"]:
        return "inconclusive", ["Marca e URL coincidem, mas falta evidência independente"]
    return "confirmed", reasons


def resolve(row, settings, crawl):
    entry, items = candidates_for(row, settings)
    outcomes, seen = [], {}
    pending_contacts = []
    for item in entry.get("historical_contacts", []):
        address = item.get("email", "")
        url = discovery.normalized_url(item.get("url"))
        if url and mail.ADDRESS.fullmatch(address):
            pending_contacts.append({**item, "email": address, "url": url,
                                     "affiliation": "manual_review", "placement": "historical_publication"})
    count = hits = attempted_pages = 0
    selected = None
    provider_error = ""
    searched = bool(entry.get("searched"))
    limit = min(3, max(1, int(settings.get("max_candidates", 2))))
    budget_hosts = settings.setdefault("_host_visits", {})
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def assess(pool):
        nonlocal count, hits, selected, attempted_pages
        # Preserve the original catalog and search order as discovery provenance.
        # Among alternatives, corroborating brand hints rank before weak hints.
        ordered = sorted(pool, key=lambda item: (item.get("origin") != "catalog",
                            not discovery.name_in_host(row["name"], item.get("url") or "")))
        for item in ordered:
            kind, target = discovery.url_kind(item.get("url"))
            source = {k: item[k] for k in ("url", "origin", "source_url") if k in item}
            source.setdefault("origin", "search")
            key = mail.host_key(target) or str(item.get("url"))
            if key in seen:
                if source not in seen[key]["origins"]:
                    seen[key]["origins"].append(source)
                continue
            result = {"url": target or item.get("url"), "kind": kind, "origin": source["origin"],
                      "source_url": item.get("source_url"), "origins": [source], "checked_at": checked,
                      "pages": [], "signals": [], "issues": [], "confidence": 0}
            seen[key] = result
            outcomes.append(result)
            if kind != "candidate":
                result.update(status="rejected", signals=["Referência externa ou URL inválida"])
                continue
            if selected or count >= limit or budget_hosts.get(key, 0) >= settings.get("max_crawls_per_host", 3):
                result.update(status="manual_review", signals=["Candidato preservado para revisão"])
                continue
            count += 1
            site, pages, hit = scan(target, crawl, settings)
            hits += hit
            if not hit:
                budget_hosts[key] = budget_hosts.get(key, 0) + 1
                attempted_pages += site.get("pages_attempted", len(pages))
            state, signals = verify(row, target, source, pages) if pages else ("unavailable", ["Nenhuma página lida"])
            result.update(status=state, signals=signals, pages=site["pages"], issues=site["issues"],
                          confidence=90 if state == "confirmed" else 40 if state == "inconclusive" else 0)
            for pub in site["sources"]:
                pending_contacts.append(dict(pub, affiliation=state))
            if state == "confirmed":
                selected = result, site, pages

    assess(items)
    if not selected and count < limit and settings.get("endpoint") and not settings.get("_paused"):
        searched = True
        try:
            assess([{**item, "origin": "provider"} for item in discovery.provider_candidates(row, settings)
                    if isinstance(item, dict)])
        except (OSError, ValueError) as exc:
            provider_error = str(exc)
    status = "confirmed" if selected else next((state for state in ("inconclusive", "unavailable", "manual_review", "rejected")
               if any(x["status"] == state and x["kind"] == "candidate" for x in outcomes)), "not_found" if searched else "search_pending")
    absence = entry.get("absence") or {}
    if not selected and not any(x["kind"] == "candidate" for x in outcomes) and (
            discovery.url_kind(absence.get("source_url"))[0] == "social"
            and absence.get("official_profile_verified") is True and discovery.NO_SITE.search(absence.get("quote", ""))):
        status = "no_site_confirmed"
    result = {"official_source": selected[0] if selected else None, "status": status, "outcomes": outcomes,
              "sites_found": sum(x["kind"] == "candidate" for x in outcomes),
              "metrics": {"pages_read": sum(len(x["pages"]) for x in outcomes), "cache_hits": hits,
                          "pages_attempted": attempted_pages,
                          "dns_failures": sum(bool(discovery.DNS.search(issue)) for x in outcomes for issue in x["issues"]),
                          "invalid_links": sum(x["kind"] == "invalid" for x in outcomes)},
              "searched": searched, "search_error": provider_error, "provider": settings.get("provider"),
              "provider_retry_until": settings.get("_retry_until"), "checked_at": checked,
              "absence": absence if status == "no_site_confirmed" else None,
              "contact_candidates": list({(mail.address_key(x["email"]), x["url"]): x for x in pending_contacts}.values())}
    return (result, *selected[1:]) if selected else (result, {"pages": [], "sources": [], "issues": []}, [])
