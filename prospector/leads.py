#!/usr/bin/env python3
"""Finds new leads and writes the cold outreach. Standard library only.

  audit      checks one business's public website for the gaps you sell a fix for
             (no online booking, not mobile-friendly, slow, no ads tag, no reviews, no online ordering)
  rank       audits every row of a leads CSV, slowly, and ranks them -> closer/leads.json
  add        puts the top leads on the board as contacts + deals (stage lead), skipping anyone suppressed
  draft      writes the opening email for one lead from the gap it found, with the legal footer
  record     logs the opening AFTER it went out, with your yes word for word (moves the deal to contacted)

    python3 leads.py audit https://harborlanedental.com
    python3 leads.py rank --csv leads.csv --offer "booking-ready websites"
    python3 leads.py add --top 10 --value 2500 --today 2026-10-19
    python3 leads.py draft --contact dana-harbor-lane
    python3 leads.py record --contact dana-harbor-lane --text-file /tmp/opening.txt --approval "yes" --at 2026-10-19T09:02

A leads CSV has the columns: name, who, type, email, website (and optionally city, phone, notes).
Find rows from public listings (a Google Maps search, a chamber of commerce list, a directory),
never from behind a login. The audit reads one public page per site, identifies itself, and waits
between sites. A tag on a page is a hint, not proof: say "looks like", never "you are not".
"""

import argparse
import csv
import datetime
import html as htmllib
import importlib.util
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import email_audit

HERE = os.path.dirname(os.path.abspath(__file__))
OPENERS = os.path.join(HERE, "openers.json")
LEADS_FILE = os.path.join("closer", "leads.json")
UA = "CloserSkill/1.0 (+https://github.com/Jakeschincariol/closer-skill; one public page per site)"
DAILY_CAP = 150
SLOW_SECONDS = 4.0
DNS_TIMEOUT = 6
EMAIL_DOMAIN_CACHE = {}
EMAIL_READY_STATUSES = {"domain_accepts_email_mailbox_unverified", "verified"}

EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
EMAIL_DOMAIN_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")

BOOKING = re.compile(r"calendly\.com|acuityscheduling|zocdoc|mindbodyonline|booksy|vagaro|squareup\.com/appointments"
                     r"|square\.site/book|setmore|simplybook|schedulicity|janeapp|nexhealth|localmed|opencare"
                     r"|book (an |your )?(appointment|online|now|a class)|schedule (an |your )?(appointment|visit)"
                     r"|request (an )?appointment|booking", re.I)
ORDERING = re.compile(r"toasttab|order\.online|square\.site|chownow|olo\.com|doordash|ubereats|grubhub"
                      r"|order (online|now|ahead|pickup)", re.I)
ADS = re.compile(r"googleadservices|AW-\d{6,}|gtag\(\s*['\"]config['\"]\s*,\s*['\"]AW-|googleads\.g\.doubleclick", re.I)
REVIEWS = re.compile(r"aggregateRating|reviewCount|testimonial|reviews|elfsight|birdeye|podium|trustindex", re.I)
VIEWPORT = re.compile(r"<meta[^>]+name=[\"']viewport[\"'][^>]*>", re.I)
TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)

# reason key -> (score, the plain-English "why")
GAPS = {
    "no-booking": (3, "No online booking"),
    "not-mobile": (3, "Site not mobile-friendly"),
    "slow": (2, "Site loads in %.0f s"),
    "no-ads": (2, "No Google Ads tag on the site"),
    "no-ordering": (2, "No online ordering"),
    "no-reviews": (1, "No reviews on site"),
    "no-site": (4, "No website found"),
}
NEEDS_BOOKING = re.compile(r"dent|chiro|spa|salon|yoga|gym|fitness|clinic|physio|therapy|vet|groom|barber|studio|med", re.I)
NEEDS_ORDERING = re.compile(r"bakery|cafe|coffee|restaurant|pizza|deli|kitchen|bar\b|food|catering", re.I)


def _pipeline():
    path = os.path.join(HERE, "..", "pipeline", "deals.py")
    if not os.path.exists(path):
        path = os.path.join(HERE, "vendor", "deals.py")
    spec = importlib.util.spec_from_file_location("closer_deals", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


P = _pipeline()


class ProspectError(Exception):
    pass


def fetch(url, timeout=15):
    if not re.match(r"^https?://", url):
        url = "https://" + url
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    start = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read(2_000_000).decode(resp.headers.get_content_charset() or "utf-8", "replace")
    return body, time.time() - start


def analyze(page, seconds, business_type=""):
    """The gaps on one page. page=None means no site could be loaded."""
    if page is None:
        k = "no-site"
        return [{"key": k, "score": GAPS[k][0], "why": GAPS[k][1]}], None
    found = []

    def gap(key, *fmt):
        score, why = GAPS[key]
        found.append({"key": key, "score": score, "why": why % fmt if fmt else why})

    if NEEDS_BOOKING.search(business_type or "") and not BOOKING.search(page):
        gap("no-booking")
    if NEEDS_ORDERING.search(business_type or "") and not ORDERING.search(page):
        gap("no-ordering")
    if not VIEWPORT.search(page):
        gap("not-mobile")
    if seconds is not None and seconds >= SLOW_SECONDS:
        gap("slow", seconds)
    if not ADS.search(page):
        gap("no-ads")
    if not REVIEWS.search(page):
        gap("no-reviews")
    m = TITLE.search(page)
    title = htmllib.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else None
    return sorted(found, key=lambda g: -g["score"]), title


def audit(url, business_type=""):
    url = (url or "").strip()
    if not url:
        gaps, _ = analyze(None, None)
        return {"url": "", "ok": False, "error": "No website listed", "gaps": gaps,
                "title": None, "seconds": None}
    try:
        page, secs = fetch(url)
    except (urllib.error.URLError, OSError, ValueError) as e:
        # A failed request does not prove the business has no website.
        return {"url": url, "ok": False, "error": str(e)[:120], "gaps": [],
                "title": None, "seconds": None}
    gaps, title = analyze(page, secs, business_type)
    return {"url": url, "ok": True, "gaps": gaps, "title": title, "seconds": round(secs, 1)}



def normalize_email(value):
    """Return a conservative normalized email address, or an empty string."""
    return (value or "").strip().strip("<>").lower()


def email_syntax_error(value):
    """Return a short syntax error, or None when the address is structurally valid."""
    address = normalize_email(value)
    if not address:
        return "No email address supplied"
    if len(address) > 254 or address.count("@") != 1:
        return "Invalid email syntax"
    local, domain = address.rsplit("@", 1)
    if not local or len(local) > 64 or not EMAIL_LOCAL_RE.fullmatch(local):
        return "Invalid email local-part"
    try:
        domain = domain.rstrip(".").encode("idna").decode("ascii")
    except UnicodeError:
        return "Invalid email domain"
    if len(domain) > 253 or "." not in domain:
        return "Email domain must be a fully qualified domain"
    labels = domain.split(".")
    if len(labels) < 2 or any(not EMAIL_DOMAIN_LABEL_RE.fullmatch(label) for label in labels):
        return "Invalid email domain"
    if len(labels[-1]) < 2:
        return "Invalid email top-level domain"
    return None


def _doh_query(domain, record_type, timeout=DNS_TIMEOUT):
    """Query public DNS-over-HTTPS for MX/A/AAAA records; returns parsed DNS JSON."""
    query = urllib.parse.urlencode({"name": domain, "type": record_type})
    req = urllib.request.Request(
        "https://dns.google/resolve?" + query,
        headers={"Accept": "application/dns-json", "User-Agent": UA},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        payload = json.loads(response.read(256_000).decode("utf-8", "replace"))
    status = payload.get("Status")
    if status == 3:
        return {"status": "nxdomain", "answers": []}
    if status != 0:
        raise OSError("DNS query returned status %r" % status)
    return {"status": "ok", "answers": payload.get("Answer") or []}


def email_domain_check(domain, timeout=DNS_TIMEOUT):
    """
    Check whether the domain has a published MX route or an A/AAAA fallback.
    This cannot verify that the individual mailbox exists.
    """
    domain = domain.lower().rstrip(".")
    if domain in EMAIL_DOMAIN_CACHE:
        return EMAIL_DOMAIN_CACHE[domain]

    try:
        mx = _doh_query(domain, "MX", timeout)
        if mx["status"] == "nxdomain":
            result = ("invalid_domain", "The email domain does not exist (DNS NXDOMAIN).")
        else:
            mx_answers = [a for a in mx["answers"] if a.get("type") == 15]
            if mx_answers:
                exchanges = []
                for answer in mx_answers:
                    parts = str(answer.get("data", "")).split()
                    exchange = parts[-1].rstrip(".") if parts else ""
                    exchanges.append(exchange)
                # RFC 7505 Null MX explicitly says the domain does not accept email.
                if exchanges and all(exchange == "" for exchange in exchanges):
                    result = ("invalid_domain", "The domain publishes Null MX and does not accept email.")
                else:
                    result = ("domain_accepts_email_mailbox_unverified",
                              "The domain publishes an MX route; the individual mailbox is not verified.")
            else:
                # SMTP permits address-record fallback when a domain has no MX.
                a = _doh_query(domain, "A", timeout)
                aaaa = _doh_query(domain, "AAAA", timeout)
                has_address = any(x.get("type") in (1, 28) for x in (a["answers"] + aaaa["answers"]))
                if has_address:
                    result = ("domain_accepts_email_mailbox_unverified",
                              "The domain has an A/AAAA fallback route; the individual mailbox is not verified.")
                else:
                    result = ("invalid_domain", "The domain has no MX or A/AAAA mail route.")
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        # A local resolver fallback can establish that a domain resolves, but not its MX.
        try:
            socket.getaddrinfo(domain, None)
            result = ("domain_accepts_email_mailbox_unverified",
                      "The domain resolves locally; MX/mailbox verification was inconclusive.")
        except OSError:
            result = ("unknown", "DNS verification could not be completed; verify manually before outreach.")

    EMAIL_DOMAIN_CACHE[domain] = result
    return result


def validate_email_address(value):
    """Validate syntax and domain routing. Never claims to verify a specific mailbox."""
    address = normalize_email(value)
    if not address:
        return {"email_normalized": "", "email_status": "missing",
                "email_reason": "No public email address was provided."}
    syntax_error = email_syntax_error(address)
    if syntax_error:
        return {"email_normalized": address, "email_status": "invalid_format",
                "email_reason": syntax_error}
    domain = address.rsplit("@", 1)[1]
    status, reason = email_domain_check(domain)
    return {"email_normalized": address, "email_status": status, "email_reason": reason}


def validate_emails(rows, wait=0.2, audit_report=None):
    """Annotate CSV rows with email validation results, caching DNS checks by domain."""
    out = []
    audited_addresses = {email_audit.address_key(item["email"]): item
                         for item in (audit_report or {}).get("addresses", [])}
    checked_domains = set()
    for row in rows:
        address = normalize_email(row.get("email"))
        domain = address.rsplit("@", 1)[-1] if address and not email_syntax_error(address) else ""
        if domain and domain not in checked_domains and checked_domains and wait > 0:
            time.sleep(wait)
        result = validate_email_address(row.get("email"))
        if domain:
            checked_domains.add(domain)
        row = dict(row)
        row.update(result)
        row["email_checked_at"] = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
        audited = audited_addresses.get(email_audit.address_key(address))
        if audited:
            row["email_classification"] = audited["status"]
            row["email_sources"] = " | ".join(dict.fromkeys(
                s["url"] for s in audited["sources"] if s["url"]))
            row["email_validation_evidence_at"] = audited["checked_at"]
            if result["email_status"] not in {"invalid_format", "invalid_domain"}:
                if audited["status"] == "invalid":
                    row.update(email_status="invalid_mailbox", email_reason=audited["reason"])
                elif audited["status"] == "temporary_failure":
                    row.update(email_status="temporary_failure", email_reason=audited["reason"])
                elif any(e["kind"] == "bounce" for e in audited["evidence"]) and audited["status"] != "verified":
                    row.update(email_status="unknown", email_reason=audited["reason"])
                elif audited["status"] == "verified":
                    row.update(email_status="verified", email_reason=audited["reason"])
            if audited["suppressed"] or audited["already_sent"] or audited["business_already_contacted"]:
                row["email_campaign_hold"] = "yes"
        out.append(row)
    return out


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        if not (r.get("name") or "").strip():
            raise ProspectError("Every row needs a business name (row: %s)" % r)
        # A blank website is valid: it is a useful lead for a website-development offer.
        r["website"] = (r.get("website") or "").strip()
    return rows


def rank(rows, audits):
    out = []
    for r, a in zip(rows, audits):
        score = sum(g["score"] for g in a["gaps"])
        why = a["gaps"][0]["why"] if a["gaps"] else (
            "Website could not be checked; manual verification needed" if a.get("error") else None
        )
        out.append(dict(r, score=score, why=why,
                        gaps=[g["key"] for g in a["gaps"]], audit=a))
    return sorted(out, key=lambda r: (-r["score"], r["name"]))


def add_leads(data, ranked, top, value, today):
    added, skipped = [], []
    for r in ranked[:top]:
        email = normalize_email(r.get("email"))
        email_status = (r.get("email_status") or "").strip()
        address_key = email_audit.address_key(email)
        if email and email_suppressed(data, email):
            skipped.append((r["name"], "on the suppression list"))
            continue
        cid = P.slug("%s %s" % ((r.get("who") or "").split(" ")[0], r["name"]))
        if P.find(data["contacts"], cid) or any(
                address_key == email_audit.address_key(c.get("email")) for c in data["contacts"] if email):
            skipped.append((r["name"], "already on the board"))
            continue
        if email and email_syntax_error(email):
            skipped.append((r["name"], "invalid email format"))
            continue
        if email_status in ("invalid_format", "invalid_domain", "invalid_mailbox", "temporary_failure"):
            skipped.append((r["name"], r.get("email_reason") or "email failed validation"))
            continue
        if email and email_status == "unknown":
            skipped.append((r["name"], "email DNS check inconclusive; verify manually"))
            continue
        if email and email_status not in EMAIL_READY_STATUSES:
            skipped.append((r["name"], "email not DNS-validated; run validate-emails first"))
            continue
        if email and r.get("email_campaign_hold") == "yes":
            skipped.append((r["name"], "already approached or suppressed in campaign history"))
            continue
        P.upsert_contact(data, id=cid, name=r.get("who") or r["name"], title=r.get("title") or None,
                         company=r["name"], email=email or None, website=r.get("website") or None, source="prospector",
                         email_status=email_status or ("not_checked" if email else "missing"),
                         email_reason=r.get("email_reason") or None,
                         email_sources=r.get("email_sources") or None,
                         email_checked_at=r.get("email_checked_at") or None,
                         notes="Why: %s" % (r.get("why") or "-"))
        P.upsert_deal(data, today, id=P.slug(r["name"]), contact_id=cid, title=r.get("offer") or "New business",
                      stage="lead", value=value, next_step="Opening email: %s" % (r.get("why") or "intro"),
                      gaps=r.get("gaps", []))
        added.append(cid)
    return added, skipped


def load_openers():
    with open(OPENERS, encoding="utf-8") as fh:
        return json.load(fh)


def email_suppressed(data, address):
    key = email_audit.address_key(address)
    if not key:
        return False
    blocked = list(data.get("suppression", []))
    blocked.extend(c.get("email") for c in data["contacts"] if c.get("do_not_contact"))
    return any(email_audit.address_key(item) == key for item in blocked)


def has_opening(data, contact):
    key = email_audit.address_key(contact.get("email"))
    ids = {contact["id"]}
    ids.update(c["id"] for c in data["contacts"]
               if key and email_audit.address_key(c.get("email")) == key)
    return any(a.get("type") == "opening" and a.get("contact_id") in ids for a in data["activities"])


def footer(me):
    if not me.get("address"):
        raise ProspectError("No business contact address in closer/pipeline.json (me.address). "
                            "This skill requires a real sender contact address in the footer. "
                            "Add it with deals.py init or edit me.address; never use the sample address.")
    return "\n\n--\n%s, %s\n%s\nNot interested? Reply \"no thanks\" and I won't email again." % (
        me.get("name") or "", me.get("company") or "", me["address"])


def short_name(company):
    """What people call the business in a sentence: "Harbor Lane Dental" -> "Harbor Lane".
    Keeps the full name when trimming would leave a single generic word."""
    trimmed = re.sub(r"\s+(dental|fitness|co\.?|company|llc|inc\.?|ltd\.?|studio|spa|loft|bakery|group)\s*$", "",
                     company, flags=re.I).strip()
    return trimmed if len(trimmed.split()) >= 2 else company


def draft(data, openers, contact_id, gap=None, offer=None):
    c = P.find(data["contacts"], contact_id)
    if c is None:
        raise ProspectError("No contact %s" % contact_id)
    if c.get("do_not_contact") or email_suppressed(data, c.get("email")):
        raise ProspectError("%s is do not contact. No email." % c["name"])
    if not c.get("email"):
        raise ProspectError("%s has no email address. Find one published on their site, or call." % c["name"])
    if email_syntax_error(c.get("email")):
        raise ProspectError("%s has an invalid email format. Correct it before drafting." % c["name"])
    if c.get("email_status") not in EMAIL_READY_STATUSES:
        raise ProspectError("%s email is not DNS-validated (status: %s). Run validate-emails or verify it manually first." %
                            (c["name"], c.get("email_status") or "not_checked"))
    if has_opening(data, c):
        raise ProspectError("%s already got an opening email. /follow-up takes it from here." % c["name"])
    deal = next((d for d in data["deals"] if d["contact_id"] == contact_id), {})
    key = gap or next((g for g in deal.get("gaps", []) if g in openers), "generic")
    t = openers.get(key, openers["generic"])
    me = data.get("me", {})
    fields = {"first": c["name"].split()[0], "company": c.get("company") or c["name"],
              "short": short_name(c.get("company") or c["name"]),
              "offer": offer or me.get("offer") or "[fill: offer]", "me": (me.get("name") or "").split(" ")[0]}
    body = t["body"].format(**fields) + footer(me)
    return {"to": c["email"], "subject": t["subject"].format(**fields), "body": body, "gap": key,
            "missing": re.findall(r"\[fill: (\w+)\]", body)}


def check_send(data, contact_id, approval, when, daily_limit=DAILY_CAP, provider_remaining=None,
               audit_report=None):
    """Preflight one exact-message-approved opening before creating/sending it."""
    ok, why = P.parse_yes(approval)
    if not ok:
        return False, "Not ready: %s." % why
    c = P.find(data["contacts"], contact_id)
    if c is None:
        return False, "No contact %s" % contact_id
    if c.get("do_not_contact") or email_suppressed(data, c.get("email")):
        return False, "Not ready: %s is do not contact." % c["name"]
    if not c.get("email") or email_syntax_error(c.get("email")):
        return False, "Not ready: %s has a missing or invalid email address." % c["name"]
    address = email_audit.address_key(c["email"])
    for item in (audit_report or {}).get("addresses", []):
        if email_audit.address_key(item["email"]) != address:
            continue
        bounced = any(event["kind"] == "bounce" for event in item["evidence"])
        if item["suppressed"] or item["already_sent"] or item["business_already_contacted"]:
            return False, "Not ready: campaign history shows prior outreach or suppression."
        if item["status"] in {"invalid", "temporary_failure"} or (item["status"] == "inconclusive" and bounced):
            return False, "Not ready: the email audit found a delivery issue. Review the latest evidence."
    if c.get("email_status") not in EMAIL_READY_STATUSES:
        return False, "Not ready: %s email is not DNS-validated (status: %s)." % (
            c["name"], c.get("email_status") or "not_checked")
    if has_opening(data, c):
        return False, "Not ready: %s already has an opening email; use /follow-up." % c["name"]
    day = when[:10]
    today_count = len([a for a in data["activities"]
                       if a.get("type") == "opening" and a.get("date", "")[:10] == day])
    effective_limit = max(0, min(daily_limit, DAILY_CAP))
    if provider_remaining is not None and provider_remaining <= 0:
        return False, "Not ready: the provider has no remaining allowance."
    if today_count >= effective_limit:
        return False, "Not ready: %d opening emails today is the cap. Try another day." % effective_limit
    return True, "Ready for one approved opening email to %s (%d of %d used today)." % (
        c["name"], today_count, effective_limit)


def record(data, contact_id, text, approval, when, subject=None):
    ok, why = P.parse_yes(approval)
    if not ok:
        return False, "Not recorded: %s." % why
    c = P.find(data["contacts"], contact_id)
    if c is None:
        return False, "No contact %s" % contact_id
    if c.get("do_not_contact") or email_suppressed(data, c.get("email")):
        return False, "Not recorded: %s is do not contact." % c["name"]
    if email_syntax_error(c.get("email")):
        return False, "Not recorded: %s has an invalid or missing email address." % c["name"]
    if c.get("email_status") not in EMAIL_READY_STATUSES:
        return False, "Not recorded: %s email is not DNS-validated (status: %s)." % (
            c["name"], c.get("email_status") or "not_checked")
    if "[fill:" in text:
        return False, "Not recorded: the message still has a [fill: ...] in it."
    day = when[:10]
    today_count = len([a for a in data["activities"] if a["type"] == "opening" and a["date"][:10] == day])
    if today_count >= DAILY_CAP:
        return False, "Not recorded: %d opening emails today is the cap. Send the rest tomorrow." % DAILY_CAP
    deal = next((d for d in data["deals"] if d["contact_id"] == contact_id and d["stage"] in P.OPEN), None)
    P.add_activity(data, date=when, contact_id=contact_id, deal_id=deal["id"] if deal else None, channel="email",
                   type="opening", direction="out", subject=subject, text=text, approval=approval)
    if deal and deal["stage"] == "lead":
        deal["stage"] = "contacted"
        deal["next_step"] = "Follow-up 1 (/follow-up)"
    return True, "Opening to %s logged (%d of %d today). /follow-up has it now." % (c["name"], today_count + 1, DAILY_CAP)


def main(argv=None):
    p = argparse.ArgumentParser(description="Find leads and write the cold outreach.")
    p.add_argument("--file", default=P.DEFAULT_FILE)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("audit")
    s.add_argument("url")
    s.add_argument("--type", default="")
    s = sub.add_parser("validate-emails")
    s.add_argument("--csv", required=True)
    s.add_argument("--out")
    s.add_argument("--wait", type=float, default=0.2)
    s.add_argument("--audit-report", help="Merge mailbox evidence and campaign holds for addresses in the CSV")
    s = sub.add_parser("audit-emails")
    s.add_argument("--csv", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--evidence", help="Read-only export of replies, bounces and sent activity")
    s.add_argument("--crm", help="Pipeline used for suppression and campaign duplicates")
    s.add_argument("--official-sites", help="JSON mapping of company name to a confirmed official site")
    s.add_argument("--previous", help="Earlier audit report used to mark previously discovered addresses")
    s = sub.add_parser("rank")
    s.add_argument("--csv", required=True)
    s.add_argument("--offer")
    s.add_argument("--out", default=LEADS_FILE)
    s.add_argument("--wait", type=float, default=2.0)
    s = sub.add_parser("add")
    s.add_argument("--leads", default=LEADS_FILE)
    s.add_argument("--top", type=int, default=10)
    s.add_argument("--value", type=float, default=0)
    s.add_argument("--today")
    s = sub.add_parser("draft")
    s.add_argument("--contact", required=True)
    s.add_argument("--gap")
    s.add_argument("--offer")
    s = sub.add_parser("check-send")
    s.add_argument("--contact", required=True)
    s.add_argument("--approval", required=True)
    s.add_argument("--at", required=True)
    s.add_argument("--daily-limit", type=int, default=DAILY_CAP)
    s.add_argument("--provider-remaining", type=int)
    s.add_argument("--audit-report")
    s = sub.add_parser("record")
    s.add_argument("--contact", required=True)
    s.add_argument("--text")
    s.add_argument("--text-file")
    s.add_argument("--subject")
    s.add_argument("--approval", required=True)
    s.add_argument("--at", required=True)
    a = p.parse_args(argv)
    try:
        if a.cmd == "audit":
            r = audit(a.url, a.type)
            print("%s  %s" % (r["url"], "(%s s)" % r["seconds"] if r["ok"] else "could not load: " + r["error"]))
            for g in r["gaps"]:
                print("  gap: %s" % g["why"])
            if not r["gaps"]:
                print("  no gaps found")
            return 0
        if a.cmd == "validate-emails":
            rows = read_csv(a.csv)
            audit_report = email_audit.read_json(a.audit_report, {})
            checked = validate_emails(rows, wait=max(0.0, a.wait), audit_report=audit_report)
            out_path = a.out or (os.path.splitext(a.csv)[0] + ".validated.csv")
            fields = list(dict.fromkeys(
                list(rows[0].keys()) + ["email_normalized", "email_status", "email_reason", "email_checked_at"]
                + (["email_classification", "email_sources", "email_validation_evidence_at", "email_campaign_hold"]
                   if a.audit_report else [])
            )) if rows else ["name", "email", "email_normalized", "email_status", "email_reason", "email_checked_at"]
            os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
            with open(out_path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(checked)
            counts = {}
            for row in checked:
                status = row["email_status"]
                counts[status] = counts.get(status, 0) + 1
            print("Email validation saved to %s" % out_path)
            for status in sorted(counts):
                print("  %-42s %d" % (status, counts[status]))
            print("Note: DNS can validate the domain's mail route, not prove that an individual mailbox exists.")
            return 0
        if a.cmd == "audit-emails":
            if not a.crm and os.path.isfile(a.file):
                a.crm = a.file
            email_audit.audit_file(a, read_csv, validate_email_address)
            return 0
        if a.cmd == "rank":
            rows = read_csv(a.csv)
            audits = []
            checked_website = False
            for r in rows:
                website = (r.get("website") or "").strip()
                if website and checked_website:
                    time.sleep(max(0.0, a.wait))
                audits.append(audit(website, r.get("type", "")))
                if website:
                    checked_website = True
                print("  checked %s" % r["name"], file=sys.stderr)
            ranked = rank(rows, audits)
            for r in ranked:
                r["offer"] = a.offer or r.get("offer")
            os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(ranked, fh, indent=2)
            for r in ranked:
                warning = " [manual check]" if r.get("audit", {}).get("error") and r["audit"].get("gaps") == [] else ""
                print("%3d  %-30s %-20s %s%s" % (r["score"], r["name"][:30], (r.get("who") or "")[:20],
                                                   r["why"] or "-", warning))
            print("Saved %d leads to %s" % (len(ranked), a.out))
            return 0
        data = P.load(a.file)
        if a.cmd == "add":
            with open(a.leads, encoding="utf-8") as fh:
                ranked = json.load(fh)
            value = int(a.value) if a.value == int(a.value) else a.value
            added, skipped = add_leads(data, ranked, a.top, value, P.today_arg(a.today))
            P.save(data, a.file)
            print("Added %d leads: %s" % (len(added), ", ".join(added)))
            for name, why in skipped:
                print("  skipped %s: %s" % (name, why))
        elif a.cmd == "draft":
            d = draft(data, load_openers(), a.contact, a.gap, a.offer)
            print("To: %s\nSubject: %s\n\n%s" % (d["to"], d["subject"], d["body"]))
            if d["missing"]:
                print("\nFill before it can go: " + ", ".join(d["missing"]))
        elif a.cmd == "check-send":
            ok, msg = check_send(data, a.contact, a.approval, a.at, a.daily_limit, a.provider_remaining,
                                 email_audit.read_json(a.audit_report, {}))
            print(msg)
            return 0 if ok else 1
        elif a.cmd == "record":
            text = a.text
            if a.text_file:
                with open(a.text_file, encoding="utf-8") as fh:
                    text = fh.read().strip()
            if not text:
                raise ProspectError("Give --text or --text-file: exactly what went out.")
            ok, msg = record(data, a.contact, text, a.approval, a.at, a.subject)
            if ok:
                P.save(data, a.file)
            print(msg)
            return 0 if ok else 1
    except (ProspectError, P.PipelineError, OSError, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
