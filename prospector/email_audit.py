"""Public web discovery and read-only email evidence for Prospector."""
import collections
import datetime as dt
import ipaddress
import json
from html.parser import HTMLParser
from pathlib import Path
import re
import socket
import sys
import time
import unicodedata
from urllib import error, parse, request, robotparser

AGENT = "Prospector"
PAGE_LIMIT = 6
CONTACT = re.compile(r"contat[oa]|contact|fale.conosco|atendimento|agendamento|agende", re.I)
ABOUT = re.compile(r"sobre|about|quem.somos|institucional|a.cl[ií]nica|unidades|equipe", re.I)
ADDRESS = re.compile(r"(?<![\w.+@-])[\w.!#$%&'*+/=?^_{}|~-]+@(?:[a-z0-9-]+\.)+[a-z]{2,63}\b", re.I)
ROLE = re.compile(r"^(contat[oa]|contact|comercial|atendimento|recep[cç][aã]o|agendamento|"
                  r"agenda|info|hello|office|vendas|orcamento|reservas|secretaria|clinic[ae]|sac)([._+-]|$)", re.I)
OTHER_ROLE = re.compile(r"^(dpo|privacy|privacidade|abuse|postmaster|noreply|no.reply|ouvidoria|prestadores|imprensa|"
                        r"financeiro|rh|carreiras|recrutamento|suporte|webmaster)([._+-]|$)", re.I)
PLACEHOLDER = re.compile(r"(^|\.)example\.(com|org|net)$|sentry|wixpress|wordpress|localhost", re.I)
PUBLIC_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com",
               "yahoo.com.br", "icloud.com", "uol.com.br", "bol.com.br", "terra.com.br"}
EXAMPLE_LOCALS = {"your", "seu", "exemplo", "you", "test", "teste", "email", "user", "usuario",
                  "nome", "seunome", "seudominio", "fulano"}
WAIT = 1.0


def clock():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def address_key(address):
    address = (address or "").strip().strip("<>").lower()
    local, sep, host = address.rpartition("@")
    if host in {"gmail.com", "googlemail.com"} and sep:
        return local.split("+", 1)[0].replace(".", "") + "@gmail.com"
    return address


def host_key(url):
    try:
        return (parse.urlsplit(url or "").hostname or "").lower().removeprefix("www.").rstrip(".")
    except ValueError:
        return ""


def clean_url(url):
    info = parse.urlsplit(url)
    params = [(k,v) for k,v in parse.parse_qsl(info.query,keep_blank_values=True)
              if not k.lower().startswith("utm_") and k.lower() not in {"gclid","fbclid"}]
    path=parse.quote(info.path or "/",safe="/%:@!$&'()*+,;=-._~")
    return parse.urlunsplit((info.scheme, info.netloc, path, parse.urlencode(params), ""))


def public_url(url, host):
    parts = parse.urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not host or host_key(url) != host
            or parts.username is not None or parts.port not in {None, 80, 443}):
        raise ValueError("Expected a public URL under the supplied official host")
    for answer in socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(answer[4][0]).is_global:
            raise ValueError("The host did not resolve exclusively to public addresses")


class OfficialRedirect(request.HTTPRedirectHandler):
    def __init__(self, host, rules, pace):
        self.host, self.rules, self.pace = host, rules, pace

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl, self.host)
        if not self.rules(newurl):
            raise ValueError("Redirect disallowed by robots.txt")
        self.pace()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def retrieve(url, host, rules, pace, *, html_only=True):
    public_url(url, host)
    if not rules(url):
        raise ValueError("Disallowed by robots.txt")
    pace()
    opener = request.build_opener(OfficialRedirect(host, rules, pace))
    req = request.Request(url, headers={"User-Agent": AGENT + "/1.0", "Accept": "text/html,text/plain"})
    with opener.open(req, timeout=6) as response:
        if html_only and response.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
            raise ValueError("Page is not HTML")
        return response.url, response.read(1_500_000).decode(
            response.headers.get_content_charset() or "utf-8", "replace")


class ContactPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.footer = 0
        self.anchor = None
        self.links = []
        self.emails = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript", "head"}:
            self.hidden += 1
        if tag == "footer":
            self.footer += 1
        if self.hidden or tag != "a":
            return
        href = dict(attrs).get("href") or ""
        if href.lower().startswith("mailto:"):
            self.emails.append((parse.unquote(href[7:].split("?", 1)[0]), "mailto"))
        elif href:
            self.anchor = [href, ""]

    def handle_data(self, text):
        if self.hidden:
            return
        if self.anchor is not None:
            self.anchor[1] += text
        self.emails.append((text, "footer" if self.footer else "visible_text"))

    def handle_endtag(self, tag):
        if tag in {"script", "style", "template", "noscript", "head"} and self.hidden:
            self.hidden -= 1
        if tag == "footer" and self.footer:
            self.footer -= 1
        if tag == "a" and self.anchor is not None:
            self.links.append(self.anchor)
            self.anchor = None


def extract(page, url):
    parser = ContactPage()
    parser.feed(page)
    emails = set()
    for fragment, placement in parser.emails:
        for match in ADDRESS.finditer(fragment):
            address = match[0].lower()
            local, host = address.rsplit("@", 1)
            if PLACEHOLDER.search(host) or OTHER_ROLE.search(local) or host.rsplit(".", 1)[-1] in {
                "png", "jpg", "jpeg", "svg", "webp", "gif", "css", "js", "ico", "woff"
            } or local in EXAMPLE_LOCALS:
                continue
            emails.add((address, placement))
    links = {}
    for href, label in parser.links:
        try:
            joined = parse.urljoin(url, href)
            if parse.urlsplit(joined).scheme not in {"http", "https"}:
                continue
            target = clean_url(joined)
        except ValueError:
            continue
        if host_key(target) != host_key(url):
            continue
        path = parse.unquote(parse.urlsplit(target).path)
        clue = f"{path} {label}"
        if re.search(r"^/(blog|tag|category|categoria|sem-categoria)/|lentes?.de.contato", clue, re.I):
            continue
        priority = 0 if CONTACT.search(clue) else 1 if ABOUT.search(clue) else None
        if priority is not None and target != clean_url(url):
            links[target] = min(priority, links.get(target, priority))
    return sorted(emails), links


def crawl(url, observer=None, fetch=None):
    fetch = fetch or retrieve
    if not url:
        return {"pages": [], "issues": ["Official site not supplied"], "sources": []}
    try:
        url = clean_url(url if "://" in url else "https://" + url)
    except ValueError as exc:
        return {"pages": [], "issues": [f"Invalid official site URL: {exc}"], "sources": []}
    host = host_key(url)
    last = 0.0
    delay = WAIT

    def pace():
        nonlocal last
        time.sleep(max(0.0, last + delay - time.monotonic()))
        last = time.monotonic()

    def allowed(_):
        return True

    robot = robotparser.RobotFileParser()
    robots_url = parse.urljoin(url, "/robots.txt")
    result = {"pages": [], "issues": [], "sources": [], "pages_attempted": 0}
    try:
        _, rules = fetch(robots_url, host, allowed, pace, html_only=False)
        robot.parse(rules.splitlines())
        delay = max(WAIT, robot.crawl_delay(AGENT) or 0)
        rate = robot.request_rate(AGENT)
        if rate and rate.requests:
            delay = max(delay, rate.seconds / rate.requests)
        if delay > 20:
            result["issues"].append("robots.txt requires a longer request interval; manual review")
            return result
    except error.HTTPError as exc:
        if exc.code not in {404, 410}:
            result["issues"].append(f"robots.txt HTTP {exc.code}")
            return result
        robot.allow_all = True
    except (OSError, ValueError) as exc:
        result["issues"].append(f"robots.txt unavailable: {exc}")
        return result

    def allowed(page_url):
        return robot.can_fetch(AGENT, page_url)

    pending = {url: -2, parse.urljoin(url, "/"): -1}
    visited = set()
    while pending and len(visited) < PAGE_LIMIT:
        target = min(pending, key=pending.get)
        pending.pop(target)
        if target in visited:
            continue
        visited.add(target)
        result["pages_attempted"] += 1
        try:
            final, content = fetch(target, host, allowed, pace)
            final = clean_url(final)
            pending.pop(final, None)
            if final in result["pages"]:
                continue
            result["pages"].append(final)
            if observer:
                observer(final, content)
            emails, links = extract(content, final)
            result["sources"].extend({"email": address, "url": final, "placement": placement}
                                     for address, placement in emails)
            for link, priority in links.items():
                if link not in visited:
                    pending[link] = min(priority, pending.get(link, priority))
        except (OSError, ValueError) as exc:
            result["issues"].append(f"{target}: {exc}")
            if isinstance(exc, error.HTTPError) and exc.code in {401, 403, 429, 503}:
                break
    return result


def delivery(event):
    """Classify the most specific code. Some relays wrap a 552 inside 550."""
    diagnostic = event.get("diagnostic", "")
    text = diagnostic.lower()
    if event.get("kind") in {"reply", "delivered"}:
        return "verified", "Confirmed by a reply or explicit delivery receipt"
    if event.get("kind") != "bounce":
        return "inconclusive", "Unrecognized evidence"
    if re.search(r"\b[245]\.2\.2\b|quota exceeded|mailbox.{0,30}full|caixa.{0,20}cheia", text):
        return "temporary_failure", "Mailbox full"
    if re.search(r"timed? ?out|tempo esgotado|timeout|connection refused", text):
        return "temporary_failure", "Mail server connection failure"
    if re.search(r"nxdomain|domain name not found|\b5\.1\.2\b", text):
        return "invalid", "Recipient domain does not exist"
    if re.search(r"\b4\.\d+\.\d+\b|^\s*4\d\d\b|temporary|tempor[aá]ri", text):
        return "temporary_failure", "Temporary SMTP failure"
    if re.search(r"\b5\.1\.1\b|unknown user|user unknown|no such user|mailbox does not exist|"
                 r"email account.{0,60}does not exist", text):
        return "invalid", "Mailbox rejected as nonexistent"
    if re.search(r"\b5\.7\.\d+\b|relay access denied", text):
        return "inconclusive", "Server policy or relay configuration rejected delivery"
    return "inconclusive", "Delivery failure without a definitive mailbox diagnosis"


def time_key(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def assess(address, events, check_dns):
    dns = check_dns(address)
    checked_at = clock()
    current = dns["email_status"]
    if current in {"invalid_domain", "invalid_format"}:
        return "invalid", dns["email_reason"], checked_at, current
    relevant = [e for e in events if e.get("kind") in {"reply", "delivered", "bounce"} and e.get("date")]
    if relevant:
        latest = max(relevant, key=lambda e: (time_key(e["date"]), e["kind"] == "bounce"))
        status, reason = delivery(latest)
        return status, reason, checked_at, current
    return "inconclusive", dns["email_reason"], checked_at, current


def publication_status(status, reason, dns, public, events):
    if (status=="inconclusive" and public and dns=="domain_accepts_email_mailbox_unverified"
            and "resolves locally" not in reason and not any(e["kind"]=="bounce" for e in events)):
        return "published"
    return status


def company_key(name):
    return "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if c.isalnum())


def plausible_business_source(email, website, company, provided_email=None):
    local, _, domain = email.rpartition("@")
    if not local or local in EXAMPLE_LOCALS:
        return False
    site = host_key(website)
    if (address_key(email) == address_key(provided_email) or domain in PUBLIC_MAIL
            or site == domain or site.endswith("." + domain) or domain.endswith("." + site)):
        return True
    # Some businesses publish a distinct mail domain containing their brand.
    brand = re.sub(r"\b(cl[ií]nica|odontologia|est[eé]tica|dental|studio|instituto|sp)\b", "", company.casefold())
    token = company_key(brand)
    return len(token) >= 5 and token in company_key(domain.split(".")[0])


def run(rows, pipeline, evidence, overrides, previous, check_dns):
    rows = [dict(r, website=overrides.get(r["name"], r["website"])) for r in rows]
    sites, candidates, events = {}, {}, collections.defaultdict(list)
    for e in evidence:
        events[address_key(e["email"])].append(e)
    historical_opens = {address_key(e["email"]) for e in evidence if e["kind"] == "sent"}
    contacts = {c["id"]: c for c in pipeline.get("contacts", [])}
    existing = {address_key(c.get("email")) for c in contacts.values()} - {""}
    suppressed = {address_key(c.get("email")) for c in contacts.values() if c.get("do_not_contact")}
    suppressed.update(address_key(s.get("email") if isinstance(s, dict) else s)
                      for s in pipeline.get("suppression", []))
    approached = {a["contact_id"] for a in pipeline.get("activities", [])
                  if a.get("channel") == "email" and a.get("direction") == "out"}
    approached.update(d["contact_id"] for d in pipeline.get("deals", []) if d.get("stage") != "lead")
    approached_hosts = {host_key(contacts[c].get("website")) for c in approached if c in contacts} - {""}
    approached_names = {company_key(contacts[c].get("company") or contacts[c].get("name") or "")
                       for c in approached if c in contacts} - {""}
    suppressed_hosts = {host_key(c.get("website")) for c in contacts.values() if c.get("do_not_contact")} - {""}
    suppressed_names = {company_key(c.get("company") or c.get("name") or "")
                        for c in contacts.values() if c.get("do_not_contact")} - {""}
    for index, row in enumerate(rows, 1):
        url, name = row["website"], row["name"]
        key = host_key(url if "://" in url else "https://" + url) if url else ""
        if url not in sites:
            sites[url] = crawl(url)
        print(f"  [{index}/{len(rows)}] {name}", file=sys.stderr, flush=True)
        result = sites[url]
        source_list = [{**s, "company": name} for s in result["sources"]
                       if plausible_business_source(s["email"], s["url"], name, row.get("email"))]
        if row.get("email"):
            source_list.append({"email": row["email"].strip(), "url": "", "placement": "input_list",
                                "company": name})
        flags = {
            "business_already_contacted": key in approached_hosts or company_key(name) in approached_names
                or address_key(row.get("email")) in historical_opens,
            "business_suppressed": key in suppressed_hosts or company_key(name) in suppressed_names
                or address_key(row.get("email")) in suppressed,
        }
        for source in source_list:
            address = source["email"]
            candidate = candidates.setdefault(address_key(address), {"email": address, "sources": [], **flags})
            for flag, value in flags.items():
                candidate[flag] |= value
            if source not in candidate["sources"]:
                candidate["sources"].append(source)
    counts = collections.Counter()
    for key, row in candidates.items():
        evidence_rows = events[key]
        status, reason, checked_at, dns_status = assess(row["email"], evidence_rows, check_dns)
        public = any(s["url"] for s in row["sources"])
        status = publication_status(status, reason, dns_status, public, evidence_rows)
        row.update(status=status, reason=reason, checked_at=checked_at, evidence=evidence_rows,
                   dns_status=dns_status,
                   public=public,
                   role_priority=bool(ROLE.search(row["email"].split("@")[0])),
                   previously_found=key in previous, crm_existing=key in existing,
                   already_sent=key in historical_opens, suppressed=key in suppressed or row["business_suppressed"])
        row["review"] = status in {"inconclusive", "temporary_failure"}
        counts[status] += 1
    inputs = {address_key(r.get("email")) for r in rows} - {""}
    addresses = sorted(candidates.values(), key=lambda r: (not r["role_priority"], r["email"].lower()))
    return {"checked_at": clock(), "clinics": [
        {"name": r["name"], "official_site": r["website"], "pages": sites[r["website"]]["pages"],
         "issues": sites[r["website"]]["issues"]} for r in rows],
        "addresses": addresses,
        "counts": {s: counts[s] for s in ("verified", "published", "invalid", "inconclusive", "temporary_failure")},
        "public_found": sum(r["public"] for r in addresses),
        "new_public": sum(r["public"] and address_key(r["email"]) not in inputs for r in addresses),
        "review": sum(r["review"] for r in addresses)}


def read_json(path, default):
    return json.loads(Path(path).read_text(encoding="utf-8-sig")) if path else default


def audit_file(args, read_csv, check_dns):
    source, destination = Path(args.csv), Path(args.out)
    protected = [source, *(Path(p) for p in (args.evidence, args.crm, args.official_sites, args.previous) if p)]
    if any(destination.resolve() == other.resolve() for other in protected):
        raise ValueError("Audit output must be separate from inputs")
    report = run(read_csv(source), read_json(args.crm, {}), read_json(args.evidence, []),
                 read_json(args.official_sites, {}),
                 {address_key(x["email"]) for x in read_json(args.previous, {}).get("addresses", [])},
                 check_dns)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in {"clinics", "addresses"}}, ensure_ascii=False))
