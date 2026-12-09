"""Persistent research queue. Each page and each company commits independently."""
import argparse
from collections import Counter
from contextlib import contextmanager
import csv
import datetime as dt
import email.utils
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib import error, parse, request

import email_audit as mail
import koda_discovery as discovery
import koda_enrich as enrich

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, spec TEXT NOT NULL, cursor TEXT NOT NULL DEFAULT '',
 pages INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
 ready REAL NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'queued');
CREATE TABLE IF NOT EXISTS cursors(job TEXT, token TEXT, PRIMARY KEY(job,token));
CREATE TABLE IF NOT EXISTS businesses(
 id INTEGER PRIMARY KEY, payload TEXT NOT NULL, result TEXT,
 discovered TEXT NOT NULL, checked TEXT, state TEXT NOT NULL DEFAULT 'queued',
 attempts INTEGER NOT NULL DEFAULT 0, ready REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS identities(key TEXT PRIMARY KEY, business INTEGER NOT NULL REFERENCES businesses(id));
CREATE TABLE IF NOT EXISTS log(day TEXT, stamp TEXT, kind TEXT, subject TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS log_day ON log(day,kind);
CREATE INDEX IF NOT EXISTS business_queue ON businesses(state,ready,id);
CREATE TABLE IF NOT EXISTS prepared(
 id TEXT PRIMARY KEY, business INTEGER NOT NULL REFERENCES businesses(id),
 recipient TEXT NOT NULL UNIQUE, day TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, source_url TEXT NOT NULL,
 UNIQUE(business));
CREATE TABLE IF NOT EXISTS claims(
 draft TEXT PRIMARY KEY REFERENCES prepared(id), day TEXT NOT NULL, stamp TEXT NOT NULL);
"""
HARD_CAP = 150


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def ident(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def day_now():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).date().isoformat()


def open_db(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=90, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    if db.execute("PRAGMA user_version").fetchone()[0]<2:
        with transaction(db):
            for item in db.execute("SELECT id,payload,result FROM businesses WHERE state!='duplicate'").fetchall():
                for payload in (item["payload"],item["result"]):
                    if payload:
                        alias=address_alias(json.loads(payload))
                        if alias:
                            db.execute("INSERT OR IGNORE INTO identities VALUES (?,?)",(alias,item["id"]))
            db.execute("PRAGMA user_version=2")
    return db


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def log(db, day, kind, subject, detail=""):
    db.execute("INSERT INTO log VALUES (?,?,?,?,?)", (day, mail.clock(), kind, str(subject), str(detail)[:600]))


def location_key(row):
    city=discovery.fold(row.get("city"))
    state=discovery.fold(row.get("state"))
    if state and city.endswith(" "+state):
        city=city[:-(len(state)+1)]
    return mail.company_key(f"{city} {state}")


def address_alias(row):
    name=mail.company_key(row["name"])
    location=location_key(row)
    address=discovery.address(row.get("address"))
    if name and location and len(address.split())>=3 and re.search(r"\b\d",address):
        return "address:"+name+":"+location+":"+mail.company_key(address)
    return ""


def keys(row):
    name = mail.company_key(row["name"])
    location = location_key(row)
    website = enrich.site_host(row.get("website"))
    unit_address=discovery.address(row.get("address"))
    unit=bool(row.get("unit") and location and unit_address and re.search(r"\b\d",unit_address))
    unit_key=mail.company_key(unit_address) if unit else ""
    phone = enrich.phone_key(row.get("phone"))
    email = mail.address_key(row.get("email"))
    result = []
    if row.get("identity_namespace") and row.get("source_id"):
        result.append("id:" + row["identity_namespace"] + ":" + row["source_id"])
    if website and not enrich.shared_host(website):
        result.append("site:" + website + (":unit:"+location+":"+unit_key if unit else ""))
    if location:
        result.append("name:" + name + ":" + location + (":unit:"+unit_key if unit else ""))
        alias=address_alias(row)
        if alias:
            result.append(alias)
    if phone and not unit:
        result.append("phone:" + phone)
    emails = {mail.address_key(e["email"]) for e in row.get("emails",[]) if e.get("sources")}
    if email and "@" in email:
        emails.add(email)
    if not unit:
        result.extend("mail:"+value for value in sorted(emails))
    return result or ["name:" + name]


def add_business(db, row, day):
    identity = keys(row)
    slots = ",".join("?" for _ in identity)
    existing = db.execute(f"SELECT DISTINCT business FROM identities WHERE key IN ({slots}) ORDER BY business",
                          identity).fetchall()
    if existing:
        business = existing[0][0]
        if len(existing) == 1:
            db.executemany("INSERT OR IGNORE INTO identities VALUES (?,?)", ((key, business) for key in identity))
            record = db.execute("SELECT state,payload FROM businesses WHERE id=?", (business,)).fetchone()
            if record["state"] == "queued":
                payload = json.loads(record["payload"])
                payload.update({k:v for k,v in row.items() if v and not payload.get(k)})
                db.execute("UPDATE businesses SET payload=? WHERE id=?", (encode(payload),business))
        log(db, day, "duplicate", business, row["name"])
        return
    business = db.execute("INSERT INTO businesses(payload,discovered) VALUES (?,?)", (encode(row), day)).lastrowid
    db.executemany("INSERT INTO identities VALUES (?,?)", ((key, business) for key in identity))
    log(db, day, "discovered", business, row["name"])


def enqueue(db, config, root):
    for spec in config.get("searches", []):
        spec = dict(spec)
        if spec["kind"] in {"csv", "pages"}:
            path = (root / spec["path"]).resolve()
            spec["path"] = str(path)
            spec["snapshot"] = hashlib.sha256(path.read_bytes()).hexdigest()
        elif spec["kind"] in {"directory","overpass"}:
            if not spec.get("storage_authorized") or not spec.get("provider"):
                raise ValueError("Configure a directory licensed for persistent storage and identify its provider.")
            if (parse.urlsplit(spec["endpoint"]).hostname or "").endswith(("google.com", "googleapis.com")):
                raise ValueError("Use Maps as a reference link. Google Places content must not enter this store.")
        else:
            raise ValueError(f"Unknown search kind: {spec['kind']}")
        with transaction(db):
            db.execute("INSERT OR IGNORE INTO jobs(id,spec) VALUES (?,?)", (ident(spec),encode(spec)))


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ProviderFailure(Exception):
    def __init__(self, message, retryable=False, delay=0):
        super().__init__(message)
        self.retryable, self.delay = retryable, delay


def retry_after(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        try:
            return max(0, email.utils.parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError, AttributeError):
            return 0


def api_json(url, spec, body=None):
    if parse.urlsplit(url).scheme!="https":
        raise ValueError("Directory endpoint must use HTTPS.")
    header = {"Accept":"application/json","User-Agent":"KodaProspector/1.0"}
    if body is not None:
        header["Content-Type"] = "application/x-www-form-urlencoded"
    if spec.get("token_env"):
        token = os.environ.get(spec["token_env"])
        if not token:
            raise ProviderFailure(f"Missing environment variable {spec['token_env']}")
        header["Authorization"] = "Bearer " + token
    try:
        req = request.Request(url,data=body,headers=header)
        with request.build_opener(NoRedirect()).open(req,timeout=25 if body else 15) as response:
            return json.loads(response.read(2_000_000))
    except error.HTTPError as exc:
        raise ProviderFailure(f"HTTP {exc.code}",exc.code==429 or exc.code>=500,
                              retry_after(exc.headers.get("Retry-After"))) from None
    except (TimeoutError,error.URLError):
        raise ProviderFailure("Directory unavailable",True) from None


def overpass_page(spec, cursor, size):
    kind = spec.get("element","node")
    bbox = spec.get("bbox",[])
    tag,value = spec.get("tag",""),spec.get("value","")
    if (kind not in {"node","way","relation"} or len(bbox)!=4 or not all(
            type(x) in {int,float} for x in bbox) or not -90<=bbox[0]<bbox[2]<=90 or not -180<=bbox[1]<bbox[3]<=180
            or not re.fullmatch(r"[\w:-]+",tag) or not re.fullmatch(r"[\w:-]+",value)):
        raise ValueError("Overpass requires one element type, a valid bbox and one exact OSM tag/value.")
    south,west,north,east = bbox
    query = (f'[out:json][timeout:18];{kind}["name"]["{tag}"="{value}"]'
             f'({south},{west},{north},{east})(if:id()>{int(cursor or 0)});out tags asc {size+1};')
    data = api_json(spec["endpoint"],spec,parse.urlencode({"data":query}).encode())
    if data.get("remark"):
        raise ProviderFailure("Overpass reported incomplete results",True)
    items = data["elements"]
    rows = []
    for item in items[:size]:
        tags = item["tags"]
        address = " ".join(tags.get(key,"") for key in ("addr:street","addr:housenumber")).strip()
        rows.append({"name":tags.get("name"),"type":spec.get("type") or value,
                     "city":tags.get("addr:city") or spec.get("city",""),"state":tags.get("addr:state") or spec.get("state",""),
                     "website":tags.get("contact:website") or tags.get("website"),
                     "phone":tags.get("contact:phone") or tags.get("phone"),"email":tags.get("contact:email") or tags.get("email"),
                     "whatsapp":tags.get("contact:whatsapp"),"instagram":tags.get("contact:instagram"),
                     "linkedin":tags.get("contact:linkedin"),
                     "address":address,"source_url":f'https://www.openstreetmap.org/{kind}/{item["id"]}',
                     "source_id":f'{kind}/{item["id"]}',"identity_namespace":"osm"})
    return rows, str(items[size-1]["id"]) if len(items)>size else ""


def page(spec, cursor, size):
    if spec["kind"]=="overpass":
        return overpass_page(spec,cursor,size)
    if spec["kind"] in {"csv","pages"}:
        raw = Path(spec["path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=spec.get("snapshot"):
            raise ValueError("Input changed since this cursor was saved. Start a new source revision.")
    if spec["kind"] == "csv":
        offset = int(cursor or "0")
        from io import StringIO
        from itertools import islice
        with StringIO(raw.decode("utf-8-sig"),newline="") as handle:
            rows = list(islice(csv.DictReader(handle),offset,offset+size+1))
        return rows[:size], str(offset+size) if len(rows)>size else ""
    if spec["kind"] == "pages":
        entry = json.loads(raw.decode("utf-8-sig"))[cursor or "first"]
    else:
        url = spec["endpoint"]
        names = dict(query=spec.get("query",""), city=spec.get("city",""), state=spec.get("state",""),
                     cursor=cursor, limit=size)
        url += ("&" if "?" in url else "?") + parse.urlencode(names)
        entry = api_json(url,spec)
    if not isinstance(entry,dict) or not isinstance(entry.get("items"),list):
        raise ValueError("Directory response must provide an items array.")
    return entry["items"], str(entry.get("next_cursor") or "")


def fetch_next(db, config, day):
    with transaction(db):
        job = db.execute("SELECT * FROM jobs WHERE state='queued' AND ready<=? ORDER BY ready,rowid LIMIT 1",
                         (time.time(),)).fetchone()
        if not job:
            return False
        spec = json.loads(job["spec"])
        provider = spec.get("provider") if spec["kind"] in {"directory","overpass"} else None
        try:
            rows, cursor = page(spec,job["cursor"],config["page_size"])
        except (ProviderFailure,ValueError,OSError,KeyError) as exc:
            attempt = job["attempts"]+1
            again = isinstance(exc,ProviderFailure) and exc.retryable and attempt < config["max_attempts"]
            delay = max(exc.delay if isinstance(exc,ProviderFailure) else 0, config["retry_seconds"] * 2**(attempt-1))
            db.execute("UPDATE jobs SET attempts=?,ready=?,state=? WHERE id=?",
                       (attempt,time.time()+delay,"queued" if again else "error",job["id"]))
            if provider and again:
                db.execute("UPDATE jobs SET ready=max(ready,?) WHERE state='queued' AND json_extract(spec,'$.provider')=?",
                           (time.time()+delay,provider))
            log(db,day,"source_error",job["id"],f"attempt {attempt}: {exc}")
            return True
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get("name"),str) or not row["name"].strip():
                log(db,day,"row_error",job["id"],"missing company name")
                continue
            row = enrich.input_row(row,spec)
            add_business(db,row,day)
        pages = job["pages"]+1
        repeated = cursor and (cursor == job["cursor"] or db.execute(
            "SELECT 1 FROM cursors WHERE job=? AND token=?",(job["id"],cursor)).fetchone())
        if cursor and not repeated:
            db.execute("INSERT INTO cursors VALUES (?,?)",(job["id"],cursor))
        capped = bool(cursor and pages >= config["max_pages"])
        state = "error" if repeated or capped else "done" if not cursor else "queued"
        db.execute("UPDATE jobs SET cursor=?,pages=?,attempts=0,ready=?,state=? WHERE id=?",
                   (cursor,pages,time.time()+config["request_interval"],state,job["id"]))
        if provider:
            db.execute("UPDATE jobs SET ready=max(ready,?) WHERE state='queued' AND json_extract(spec,'$.provider')=?",
                       (time.time()+config["request_interval"],provider))
        log(db,day,"page",job["id"],f"{pages}: {len(rows)} rows")
        if repeated or capped:
            log(db,day,"source_error",job["id"],"repeated cursor" if repeated else "page budget reached")
        return True


def research_next(db, config, day, evidence):
    with transaction(db):
        item = db.execute("SELECT * FROM businesses WHERE state='queued' AND ready<=? ORDER BY id LIMIT 1",
                          (time.time(),)).fetchone()
        if not item:
            return False
        attempt = item["attempts"]+1
        try:
            result = enrich.research(json.loads(item["payload"]), config, evidence)
        except (OSError, ValueError) as exc:
            again = attempt < config["max_attempts"]
            db.execute("UPDATE businesses SET state=?, attempts=?, ready=? WHERE id=?",
                       ("queued" if again else "error",attempt,time.time()+config["retry_seconds"]*2**(attempt-1),item["id"]))
            log(db,day,"research_error",item["id"],f"attempt {attempt}: {exc}")
            return True
        finding = result.get("site_discovery") or {}
        transient = finding.get("status") == "unavailable" and any(
            re.search(r"timed?\s*out|connection reset|temporar", issue, re.I)
            for outcome in finding.get("outcomes", []) for issue in outcome.get("issues", []))
        if transient and attempt < min(2, config["max_attempts"]):
            db.execute("UPDATE businesses SET state='queued', attempts=?, ready=?, result=? WHERE id=?",
                       (attempt,time.time()+max(30,config["retry_seconds"]),encode(result),item["id"]))
            log(db,day,"website_issue",item["id"],"Transient read failure; one delayed retry")
            return True
        # Keep discovered aliases in the same transaction. A secondary company remains a review row
        # when an alias links two existing businesses; it does not count toward the target.
        collisions = {}
        for key in keys(result):
            owner = db.execute("SELECT b.id,b.state FROM identities i JOIN businesses b ON b.id=i.business WHERE i.key=?",
                               (key,)).fetchone()
            if owner and owner["id"]!=item["id"]:
                collisions[owner["id"]] = owner["state"]
        previous = next((other for other,state in collisions.items() if state=="done"),None)
        if previous is not None:
            db.execute("UPDATE businesses SET state='duplicate', checked=?, result=?, attempts=? WHERE id=?",
                       (day,encode(result),attempt,item["id"]))
            db.execute("UPDATE identities SET business=? WHERE business=?",(previous,item["id"]))
            log(db,day,"duplicate",item["id"],f"enrichment matched {previous}")
            return True
        for other,state in collisions.items():
            if state!="duplicate":
                db.execute("UPDATE businesses SET state='duplicate' WHERE id=?",(other,))
                log(db,day,"duplicate",other,f"matched enriched business {item['id']}")
            db.execute("UPDATE identities SET business=? WHERE business=?",(item["id"],other))
        db.executemany("INSERT OR IGNORE INTO identities VALUES (?,?)",((key,item["id"]) for key in keys(result)))
        db.execute("UPDATE businesses SET state='done',checked=?,result=?,attempts=? WHERE id=?",
                   (day,encode(result),attempt,item["id"]))
        log(db,day,"researched",item["id"],result["name"])
        for issue in result["issues"]:
            log(db,day,"website_issue",item["id"],issue)
        return True


def completed(db, day):
    return db.execute("SELECT result FROM businesses WHERE state='done' AND checked=?",(day,)).fetchall()


def public_count(rows):
    return len({mail.address_key(e["email"]) for row in rows for e in json.loads(row[0])["emails"]
                if e["sources"] and e["status"] in {"published","verified"}})


def work(db, config, day, evidence):
    directory=config.get("discovery",{})
    if directory.get("provider"):
        stored=db.execute("""SELECT max(json_extract(result,'$.site_discovery.provider_retry_until'))
              FROM businesses WHERE json_extract(result,'$.site_discovery.provider')=?""",
              (directory["provider"],)).fetchone()[0]
        if stored and stored>time.time():
            directory.update(_paused=True,_retry_until=stored)
    steps = 0
    while steps < config["max_steps"]:
        rows = completed(db,day)
        if len(rows)>=config["company_target"] and public_count(rows)>=config["published_target"]:
            return "targets_met"
        if research_next(db,config,day,evidence) or fetch_next(db,config,day):
            steps += 1
            continue
        ready = db.execute("""SELECT MIN(ready) FROM (
          SELECT ready FROM jobs WHERE state='queued' UNION ALL
          SELECT ready FROM businesses WHERE state='queued')""").fetchone()[0]
        if ready is None:
            return "sources_exhausted"
        wait = max(0,ready-time.time())
        if wait > config["max_idle_seconds"]:
            return "waiting_for_retry"
        time.sleep(wait)
    return "step_budget_reached"


DEFAULTS = {"company_target":500,"published_target":150,"published_stretch":200,"max_steps":3000,
            "page_size":40,"max_pages":40,"request_interval":2,"max_attempts":3,
            "retry_seconds":10,"max_idle_seconds":20,"priority_segments":[],"investment_signals":{},
            "preparation_limit":150}


def configuration(path):
    config = {**DEFAULTS, **read(path)}
    config.setdefault("discovery",{})
    for key in ("company_target","published_target","published_stretch","max_steps","page_size","max_pages","max_attempts"):
        if type(config[key]) is not int or config[key]<1:
            raise ValueError(f"{key} must be a positive integer")
    for key in ("request_interval","retry_seconds","max_idle_seconds"):
        if not isinstance(config[key],(int,float)) or config[key]<0:
            raise ValueError(f"{key} must be nonnegative")
    if type(config["preparation_limit"]) is not int or not 0<=config["preparation_limit"]<=HARD_CAP:
        raise ValueError("preparation_limit must be between 0 and 150")
    if "discovery" in config:
        settings = config["discovery"]
        if not isinstance(settings,dict):
            raise ValueError("discovery must be a JSON object")
        if settings.get("strategy", "phase2") not in {"hybrid", "phase2"}:
            raise ValueError("discovery.strategy must be hybrid or phase2")
        for option, minimum in (("cache_seconds",0),("evidence_ttl_seconds",0),("max_crawls_per_host",1)):
            if option in settings and (type(settings[option]) is not int or settings[option] < minimum):
                raise ValueError(f"discovery.{option} must be an integer of at least {minimum}")
        if type(settings.get("max_candidates",3)) is not int or not 1<=settings.get("max_candidates",3)<=8:
            raise ValueError("discovery.max_candidates must be between 1 and 8")
        if settings.get("manifest"):
            settings["candidates"]=read(Path(path).resolve().parent/settings["manifest"])
        if not isinstance(settings.get("candidates",{}),dict):
            raise ValueError("discovery manifest must be keyed by company or source ID")
    return config


def events_at(path):
    from collections import defaultdict
    result = defaultdict(list)
    for event in read(path) if path else []:
        if event.get("email") and event.get("kind"):
            result[mail.address_key(event["email"])].append(event)
    return result


def relevant_day(value):
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z","+00:00"))
        if parsed.tzinfo:
            parsed = parsed.astimezone(dt.timezone(dt.timedelta(hours=-3)))
        return parsed.date().isoformat()
    except (AttributeError,ValueError):
        return ""


def crm_state(crm, evidence):
    contacts = {c["id"]:c for c in crm.get("contacts",[])}
    stopped = {mail.address_key(c.get("email")) for c in contacts.values() if c.get("do_not_contact")}
    stopped.update(mail.address_key(item) for item in crm.get("suppression",[]) if isinstance(item,str))
    approached = set()
    for a in crm.get("activities",[]):
        if a.get("type") in {"opening","reply","followup"}:
            approached.add(a.get("contact_id"))
    approached.update(d.get("contact_id") for d in crm.get("deals",[]) if d.get("stage")!="lead")
    blocked_businesses = set()
    blocked_emails = stopped - {""}
    for cid,contact in contacts.items():
        address = mail.address_key(contact.get("email"))
        if cid in approached or contact.get("do_not_contact") or (address and address in blocked_emails):
            blocked_emails.add(address)
            row = {"name":contact.get("company") or contact.get("name") or "",
                   "website":contact.get("website") or "", "phone":contact.get("phone") or ""}
            blocked_businesses.update(k for k in campaign_keys(row) if k != "name:")
            if contact.get("company"):
                blocked_businesses.add("company:"+mail.company_key(contact["company"]))
    for address,events in evidence.items():
        if any(e["kind"] in {"sent","reply","opt_out","declined","bounce"} for e in events):
            blocked_emails.add(address)
    return blocked_emails - {""}, blocked_businesses


def campaign_keys(row):
    """Campaign holds stay conservative even when separate branches are preserved."""
    result=set(keys(row))
    site=enrich.site_host(row.get("website"))
    phone=enrich.phone_key(row.get("phone"))
    if site and not enrich.shared_host(site):
        result.add("site:"+site)
    if phone:
        result.add("phone:"+phone)
    return result


def candidates(row, crm, evidence, hold=None):
    blocked_emails, blocked_company_keys = hold if hold is not None else crm_state(crm,evidence)
    if ("company:"+mail.company_key(row["name"]) in blocked_company_keys
            or any(k in blocked_company_keys for k in campaign_keys(row))):
        return set()
    if any(mail.address_key(e["email"]) in blocked_emails for e in row["emails"]):
        return set()
    return {mail.address_key(e["email"]) for e in row["emails"] if e["status"] in {"verified","published"} and e["sources"]}


def prepare(db, entries, day, config, crm, evidence):
    limit = max(0,min(HARD_CAP,config.get("preparation_limit",HARD_CAP)))
    with transaction(db):
        used = db.execute("SELECT count(*) FROM prepared WHERE day=?",(day,)).fetchone()[0]
        added = []
        hold = crm_state(crm,evidence)
        for entry in entries:
            if used>=limit:
                break
            row = db.execute("SELECT result FROM businesses WHERE id=? AND state='done'",(entry["business"],)).fetchone()
            if not row:
                raise ValueError(f"Unknown researched business {entry['business']}")
            business = json.loads(row[0])
            recipient = mail.address_key(entry["recipient"])
            if recipient not in candidates(business,crm,evidence,hold):
                continue
            subject,body = entry["subject"].strip(),entry["body"].strip()
            if not subject or not body or len(body.split())>90 or "[fill:" in body:
                raise ValueError("Provide a complete subject and body of at most 90 words.")
            evidence_urls = {op["url"] for op in business["opportunities"]}
            evidence_urls.update(item["url"] for item in business["observed"].values())
            evidence_urls.update(business["pages"])
            if entry.get("source_url") not in evidence_urls:
                raise ValueError("The draft needs a URL from the researched official evidence.")
            if db.execute("SELECT 1 FROM prepared WHERE body=?",(body,)).fetchone():
                continue
            digest = ident([entry["business"],entry["recipient"].strip().lower(),subject,body])
            changed = db.execute("INSERT OR IGNORE INTO prepared VALUES (?,?,?,?,?,?,?)",
                                 (digest,entry["business"],recipient,day,subject,body,entry["source_url"])).rowcount
            if changed:
                used += 1
                added.append(digest)
                log(db,day,"prepared",entry["business"],digest)
    return added


def preflight(db, draft, message, approval, day, provider_remaining, daily_limit, crm, evidence):
    with transaction(db):
        if db.execute("SELECT 1 FROM claims WHERE draft=?",(draft,)).fetchone():
            return False
        return claim_if_ready(db,draft,message,approval,day,provider_remaining,daily_limit,crm,evidence)


def claim_if_ready(db, draft, message, approval, day, provider_remaining, daily_limit, crm, evidence):
    from leads import P, validate_email_address
    if not P.parse_yes(approval)[0] or provider_remaining<=0:
        return False
    item = db.execute("SELECT p.*, b.result FROM prepared p JOIN businesses b ON b.id=p.business WHERE p.id=? AND b.state='done'",
                      (draft,)).fetchone()
    if not item:
        return False
    if ident([item["business"],message["recipient"].strip().lower(),message["subject"],message["body"]]) != draft:
        return False
    if item["recipient"] not in candidates(json.loads(item["result"]),crm,evidence):
        return False
    sent = sum(a.get("type")=="opening" and a.get("direction")=="out" and relevant_day(a.get("date",""))==day
               for a in crm.get("activities",[]))
    dated = [e for events in evidence.values() for e in events
             if e["kind"]=="sent" and relevant_day(e.get("date",""))==day]
    historical = len({e.get("url") or e.get("message_id") or str(i) for i,e in enumerate(dated)})
    claims = db.execute("SELECT count(*) FROM claims WHERE day=?",(day,)).fetchone()[0]
    # Count outstanding claims conservatively when the imported sent records cannot be reconciled.
    if sent+historical+claims >= max(0,min(HARD_CAP,daily_limit)) or claims>=provider_remaining:
        return False
    dns = validate_email_address(message["recipient"])
    if dns["email_status"]!="domain_accepts_email_mailbox_unverified" or "resolves locally" in dns["email_reason"]:
        return False
    db.execute("INSERT INTO claims VALUES (?,?,?)",(draft,day,mail.clock()))
    log(db,day,"reserved",draft,"exact-message preflight")
    return True


def release_unsent(db, draft, day, crm, evidence):
    with transaction(db):
        item = db.execute("SELECT p.recipient,p.business,b.result FROM claims c JOIN prepared p ON p.id=c.draft "
                          "JOIN businesses b ON b.id=p.business WHERE c.draft=?",(draft,)).fetchone()
        if not item or item["recipient"] not in candidates(json.loads(item["result"]),crm,evidence):
            return False
        db.execute("DELETE FROM claims WHERE draft=?",(draft,))
        log(db,day,"released",draft,"operator confirmed unsent")
        return True


def export_ranked(db, ids, crm, evidence):
    output = []
    hold = crm_state(crm,evidence)
    for business in dict.fromkeys(ids):
        item = db.execute("SELECT result FROM businesses WHERE id=? AND state='done'",(business,)).fetchone()
        if not item:
            continue
        row = json.loads(item["result"])
        allowed = candidates(row,crm,evidence,hold)
        chosen = next((e for e in row["emails"] if mail.address_key(e["email"]) in allowed),None)
        if not chosen:
            continue
        item = {key:row.get(key) for key in ("name","who","type","website","city","title","score")}
        item.update(email=chosen["email"],email_checked_at=chosen["checked_at"],
                    email_status="verified" if chosen["status"]=="verified" else chosen["dns"],
                    email_sources=" | ".join(dict.fromkeys(s["url"] for s in chosen["sources"])),
                    why=row["opportunities"][0]["observation"] if row["opportunities"] else "Revisar oportunidade no site")
        output.append(item)
    return output


def dashboard(db, day, crm, evidence, config, reason="status"):
    records = [dict(id=row["id"],**json.loads(row["result"])) for row in db.execute(
        "SELECT id,result FROM businesses WHERE state='done' AND checked=? ORDER BY id",(day,))]
    addresses = {}
    for row in records:
        for item in row["emails"]:
            addresses.setdefault(mail.address_key(item["email"]),item)
    metrics = Counter({row[0]:row[1] for row in db.execute(
        "SELECT kind,count(*) FROM log WHERE day=? GROUP BY kind",(day,))})
    email_counts = Counter(e["status"] for e in addresses.values())
    campaign = {}
    for address,items in evidence.items():
        for item in items:
            if relevant_day(item.get("date",""))==day:
                campaign.setdefault(item["kind"],set()).add(address)
    contact_emails = {c["id"]:mail.address_key(c.get("email")) for c in crm.get("contacts",[])}
    for a in crm.get("activities",[]):
        if relevant_day(a.get("date",""))!=day:
            continue
        key = contact_emails.get(a.get("contact_id")) or a.get("contact_id")
        kind = {"opening":"sent","meeting":"meeting","reply":"reply"}.get(a.get("type"))
        if kind and key:
            campaign.setdefault(kind,set()).add(key)
    linked = {row["recipient"] for row in db.execute("SELECT recipient FROM prepared WHERE day=?",(day,))}
    hold = crm_state(crm,evidence)
    qualified_set = {r["id"] for r in records if r["score"]>=60 and any(
        e["status"] in {"published","verified"} and e["sources"] for e in r["emails"])}
    prepared_businesses = {r[0] for r in db.execute("SELECT business FROM prepared WHERE day=?",(day,))}
    totals = {"researched":len(records),"found":metrics["discovered"],"duplicates":metrics["duplicate"],
              "emails":len(addresses),"official_published":sum(bool(e["sources"]) for e in addresses.values()),
              "eligible_published":public_count([(encode(r),) for r in records]),
              "verified":email_counts["verified"],"invalid":email_counts["invalid"],
              "inconclusive":email_counts["inconclusive"],"temporary":email_counts["temporary_failure"],
              "no_email":sum(not r["emails"] for r in records),"whatsapp":sum(bool(r["whatsapp"]) for r in records),
              "no_site_found":sum(r["site_status"]=="not_found" for r in records),
              "site_unavailable":sum(r["site_status"]=="unavailable" for r in records),
              "qualified":len(qualified_set),"eligible_now":sum(r["id"] in qualified_set and bool(
                  candidates(r,crm,evidence,hold)) for r in records),"prepared":len(linked)}
    checks = [r["site_discovery"] for r in records if r.get("site_discovery")]
    totals.update(sites_found=sum(bool(x["sites_found"]) for x in checks),
                  sites_confirmed=sum(x["status"]=="confirmed" for x in checks),
                  no_site_confirmed=sum(x["status"]=="no_site_confirmed" for x in checks),
                  sites_search_pending=sum(x["status"]=="search_pending" for x in checks),
                  sites_unconfirmed=sum(x["status"] in {"unconfirmed","inconclusive","manual_review"} for x in checks),
                  email_dns_inconclusive=sum(e.get("dns")=="unknown" for e in addresses.values()),
                  published_status=email_counts["published"])
    totals.update({k:sum(x["metrics"].get(k,0) for x in checks)
                   for k in ("pages_attempted","pages_read","dns_failures","invalid_links")})
    domain_states = {}
    for check in checks:
        for candidate in check["outcomes"]:
            if candidate.get("kind") == "candidate":
                domain_states.setdefault(enrich.site_host(candidate["url"]), set()).add(candidate["status"])
    totals["companies_researched"] = metrics["researched"] + db.execute("SELECT count(*) FROM businesses WHERE state='duplicate' AND checked=?", (day,)).fetchone()[0]
    totals["companies_unique"] = len(records)
    totals["companies_without_located_site"] = sum(not r.get("website") for r in records)
    totals["candidate_domains"] = len(domain_states)
    for label, states in (("confirmed", {"confirmed"}), ("rejected", {"rejected"}),
                          ("inconclusive", {"inconclusive","unconfirmed","manual_review","weak_affiliation"}),
                          ("unavailable", {"unavailable"})):
        totals["domains_"+label] = sum(bool(states & observed) for observed in domain_states.values())
    totals["emails_with_dns"] = sum(e.get("dns") == "domain_accepts_email_mailbox_unverified"
                                    for e in addresses.values())
    totals["official_pages_read"]=sum(len(r["pages"]) for r in records if r.get("site_discovery",{}).get("status")=="confirmed")
    totals.update({metric:len(campaign.get(event,set())) for metric,event in (
        ("sent","sent"),("delivery_failure","bounce"),("replies","reply"),
        ("interested","interested"),("meetings","meeting"))})
    sent = campaign.get("sent",set())
    replies = sent & campaign.get("reply",set())
    interested = replies & campaign.get("interested",set())
    meeting = interested & campaign.get("meeting",set())
    rates = {
        "public_email_per_company":(sum(any(e["sources"] for e in r["emails"]) for r in records),len(records)),
        "qualified_per_researched":(len(qualified_set),len(records)),
        "prepared_among_qualified":(len(qualified_set & prepared_businesses),len(qualified_set)),
        "sent_among_prepared":(len(sent&linked),len(linked)),
        "failure_among_sent":(len(sent&campaign.get("bounce",set())),len(sent)),
        "reply_among_sent":(len(replies),len(sent)),
        "interest_among_replies":(len(interested),len(replies)),
        "meeting_among_interested":(len(meeting),len(interested)),
    }
    return {"day":day,"stop":reason,"metrics":totals,"osm_attribution":any(
                r.get("identity_namespace")=="osm" for r in records),
            "targets":{k:config[k] for k in ("company_target","published_target","published_stretch")},
            "rates":{k:{"numerator":n,"denominator":d,"fraction":n/d if d else None} for k,(n,d) in rates.items()},
            "records":records,"activity":dict(metrics),
            "jobs":[dict(row) for row in db.execute("SELECT id,state,pages,attempts FROM jobs")],
            "errors":[dict(row) for row in db.execute("SELECT stamp,kind,subject,detail FROM log WHERE day=? AND kind IN ('source_error','research_error','row_error','website_issue')",(day,))]}


def write_report(path, report):
    from html import escape
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    atomic_text(path,encode(report)+"\n")
    labels = {"researched":"Pesquisadas","found":"Únicas encontradas","duplicates":"Duplicatas descartadas",
              "emails":"E-mails distintos","official_published":"Publicados em fonte oficial","eligible_published":"Publicados ou verificados com rota","verified":"Verificados","invalid":"Inválidos",
              "inconclusive":"Inconclusivos","temporary":"Falhas temporárias","no_email":"Empresas sem e-mail",
              "whatsapp":"Com WhatsApp","no_site_found":"Site não encontrado","site_unavailable":"Site inacessível",
              "qualified":"Qualificados na pesquisa","eligible_now":"Elegíveis agora","prepared":"Preparados","sent":"Enviados","delivery_failure":"Falhas de entrega",
              "companies_researched":"Empresas pesquisadas","companies_unique":"Empresas únicas",
              "candidate_domains":"Domínios candidatos","domains_confirmed":"Domínios confirmados",
              "domains_rejected":"Domínios rejeitados","domains_inconclusive":"Domínios inconclusivos",
              "domains_unavailable":"Domínios inacessíveis","emails_with_dns":"E-mails com rota DNS",
              "companies_without_located_site":"Empresas sem site oficial localizado",
              "sites_found":"Empresas com site candidato","sites_confirmed":"Sites oficiais confirmados",
              "no_site_confirmed":"Ausência de site confirmada","sites_search_pending":"Descoberta de site pendente",
              "sites_unconfirmed":"Domínios sem vínculo confirmado","email_dns_inconclusive":"DNS de e-mail inconclusivo",
              "published_status":"Classificados como publicados",
              "pages_attempted":"Páginas visitadas","pages_read":"Páginas lidas com sucesso",
              "official_pages_read":"Páginas oficiais lidas",
              "dns_failures":"Falhas de DNS na coleta","invalid_links":"Links inválidos na coleta",
              "replies":"Respostas","interested":"Interessados","meetings":"Reuniões"}
    def rows(items):
        return "".join("<tr>"+"".join(f"<td>{escape(str(x))}</td>" for x in row)+"</tr>" for row in items)
    rate_labels = {"public_email_per_company":"Com e-mail público entre pesquisadas",
                   "qualified_per_researched":"Qualificadas entre pesquisadas",
                   "prepared_among_qualified":"Preparadas entre qualificadas",
                   "sent_among_prepared":"Enviadas entre preparadas",
                   "failure_among_sent":"Falhas entre envios",
                   "reply_among_sent":"Respostas entre envios",
                   "interest_among_replies":"Interesse entre respostas",
                   "meeting_among_interested":"Reuniões entre interessados"}
    rates = [(rate_labels[k],f'{v["numerator"]}/{v["denominator"]}',
              "—" if v["fraction"] is None else f'{v["fraction"]:.1%}') for k,v in report["rates"].items()]
    body = rows((r["name"],r["city"],r["type"],r["score"],r["priority"],r["email"],
                 " | ".join(f'{item["factor"]} {item["points"]} ({item["evidence"]})' for item in r["score_reasons"]))
                for r in report["records"])
    problems = rows((e["stamp"],e["kind"],e["detail"]) for e in report["errors"])
    day_label = dt.date.fromisoformat(report["day"]).strftime("%d/%m/%Y")
    status = {"report_only":"Consulta à fila salva","targets_met":"Metas atingidas",
              "sources_exhausted":"Fontes esgotadas","waiting_for_retry":"Aguardando nova tentativa",
              "step_budget_reached":"Limite desta execução atingido"}.get(report["stop"],report["stop"])
    title = f'KODA Prospector em {day_label}'
    html = f'''<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{title}</title><style>body{{font:16px system-ui;max-width:1200px;margin:auto;padding:24px;color:#243547}}
    table{{border-collapse:collapse;width:100%;margin:0 0 36px}}td,th{{padding:9px;text-align:left;border-bottom:1px solid #d8e1e7;overflow-wrap:anywhere}}
    th{{background:#eff4f7}}.table{{overflow:auto}}h1{{margin-bottom:4px}}p{{color:#40596c}}</style>
    <h1>{title}</h1><p>Meta de {report["targets"]["company_target"]} empresas e {report["targets"]["published_target"]} contatos publicados.
    {escape(status)}.</p><h2>Operação</h2><table>{rows((labels[k],v) for k,v in report["metrics"].items())}</table>
    <h2>Conversão por coorte diária</h2><table><tr><th>Etapa</th><th>Base</th><th>Taxa</th></tr>{rows(rates)}</table>
    <h2>Empresas e pontuação</h2><div class="table"><table><tr><th>Empresa</th><th>Cidade</th><th>Segmento</th>
    <th>Pontos</th><th>Prioridade</th><th>E-mail</th><th>Evidências</th></tr>{body}</table></div>
    <h2>Ocorrências</h2><table>{problems}</table>{'<p>Dados cartográficos © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>, ODbL.</p>' if report["osm_attribution"] else ''}</html>'''
    atomic_text(path.with_suffix(".html"),html)


def atomic_text(path, text):
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as tmp:
        tmp.write(text)
    try:
        os.replace(tmp.name,path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def main(argv=None):
    import sys
    parser = argparse.ArgumentParser(description="KODA Prospector")
    parser.add_argument("--config",required=True)
    parser.add_argument("--db",default="closer/koda.sqlite")
    parser.add_argument("--day",default=day_now())
    parser.add_argument("--crm")
    parser.add_argument("--evidence")
    commands = parser.add_subparsers(dest="command",required=True)
    for command in ("run","report"):
        commands.add_parser(command).add_argument("--out",required=True)
    review = commands.add_parser("review-selective")
    review.add_argument("--out",required=True)
    review.add_argument("--limit",type=int,default=20)
    cmd = commands.add_parser("refresh-discovery")
    cmd.add_argument("--ids",required=True,type=int,nargs="+")
    cmd.add_argument("--include-confirmed",action="store_true",help="Re-audit selected sites after contradictory evidence")
    cmd = commands.add_parser("prepare")
    cmd.add_argument("--messages",required=True)
    cmd = commands.add_parser("export-ranked")
    cmd.add_argument("--ids",required=True,type=int,nargs="+")
    cmd.add_argument("--out",required=True)
    cmd = commands.add_parser("preflight")
    cmd.add_argument("--draft",required=True)
    cmd.add_argument("--message",required=True)
    cmd.add_argument("--approval",required=True)
    cmd.add_argument("--provider-remaining",required=True,type=int)
    cmd.add_argument("--daily-limit",required=True,type=int)
    cmd = commands.add_parser("release")
    cmd.add_argument("--draft",required=True)
    cmd.add_argument("--confirmed-unsent",required=True,action="store_true")
    a = parser.parse_args(argv)
    try:
        dt.date.fromisoformat(a.day)
        config = configuration(a.config)
        db = open_db(a.db)
        if a.command in {"run","review-selective"}:
            from koda_cache import EvidenceCache
            settings = config["discovery"]
            cache = EvidenceCache(Path(a.db).with_suffix(".evidence.sqlite"),
                                  ttl=settings.get("evidence_ttl_seconds",86400),
                                  refresh=settings.get("refresh_evidence",False))
            config["_crawl"] = cache.crawl
            if a.command == "run":
                settings["strategy"] = "phase2"
        crm = read(a.crm) if a.crm else {}
        evidence = events_at(a.evidence)
        if a.command == "review-selective":
            import koda_selective
            if a.limit < 1:
                raise ValueError("review limit must be positive")
            output = Path(a.out).resolve()
            if output.suffix.lower() != ".json" or output in {
                    Path(p).resolve() for p in (a.db,a.config,a.crm,a.evidence,cache.path) if p}:
                raise ValueError("Review output must be a separate .json file")
            started = time.perf_counter()
            rows = []
            for record in db.execute("SELECT id,result FROM businesses WHERE state='done' AND checked=? ORDER BY id",(a.day,)):
                lead = json.loads(record["result"])
                result = koda_selective.review(lead,cache.crawl,evidence)
                if result is not None:
                    rows.append(dict(id=record["id"],**result))
                if len(rows) >= a.limit:
                    break
            output.parent.mkdir(parents=True,exist_ok=True)
            atomic_text(output, encode({"cases":rows,"outcomes":dict(Counter(r["status"] for r in rows)),
                                        "reviewed":len(rows),"cache_hits":cache.hits,
                                        "seconds":round(time.perf_counter()-started,3)})+"\n")
        elif a.command in {"run","report"}:
            candidates_paths = (Path(a.out).resolve(),Path(a.out).with_suffix(".html").resolve())
            protected = (a.db,a.config,a.crm,a.evidence)
            if Path(a.out).suffix.lower()!=".json" or any(Path(p).resolve() in candidates_paths for p in protected if p):
                raise ValueError("Report output must be a separate .json file")
            reason = "report_only"
            if a.command=="run":
                enqueue(db,config,Path(a.config).resolve().parent)
                reason = work(db,config,a.day,evidence)
            report = dashboard(db,a.day,crm,evidence,config,reason)
            write_report(a.out,report)
            print(encode({"stop":reason,"metrics":report["metrics"]}))
        elif a.command=="refresh-discovery":
            resumed=0
            with transaction(db):
                for business in dict.fromkeys(a.ids):
                    changed=db.execute("""UPDATE businesses SET state='queued',attempts=0,ready=0
                        WHERE id=? AND state='done' AND (? OR
                        json_extract(result,'$.site_discovery.status') IN ('search_pending','not_found','unconfirmed','unavailable','inconclusive','manual_review','rejected')
                        OR json_extract(result,'$.site_discovery.status') IS NULL
                        )""",(business,int(a.include_confirmed))).rowcount
                    if changed:
                        resumed+=1
                        log(db,a.day,"discovery_requeued",business)
            print(encode({"requeued":resumed}))
        elif a.command=="prepare":
            if not a.crm or not a.evidence:
                raise ValueError("Provide current CRM and Gmail evidence to stage messages.")
            print(encode({"prepared":prepare(db,read(a.messages),a.day,config,crm,evidence)}))
        elif a.command=="export-ranked":
            if not a.crm or not a.evidence:
                raise ValueError("Provide current CRM and Gmail evidence to export selected leads.")
            target = Path(a.out)
            if target.suffix.lower()!=".json" or target.resolve() in {
                    Path(p).resolve() for p in (a.crm,a.evidence,a.config,a.db)}:
                raise ValueError("Ranked export requires a separate JSON output")
            output = export_ranked(db,a.ids,crm,evidence)
            target.parent.mkdir(parents=True,exist_ok=True)
            atomic_text(target,encode(output)+"\n")
            print(encode({"exported":len(output)}))
        elif a.command=="preflight":
            if not a.crm or not a.evidence:
                raise ValueError("Provide current CRM and Gmail evidence for preflight.")
            if a.day != day_now():
                raise ValueError("Preflight must use the current campaign day.")
            ready = preflight(db,a.draft,read(a.message),a.approval,a.day,a.provider_remaining,a.daily_limit,crm,evidence)
            print(encode({"approved_to_review_for_send":ready}))
            return 0 if ready else 1
        elif a.command=="release":
            if not a.crm or not a.evidence or a.day!=day_now():
                raise ValueError("Releasing requires current CRM, Gmail evidence and campaign day.")
            released = release_unsent(db,a.draft,a.day,crm,evidence)
            print(encode({"released":released}))
            return 0 if released else 1
    except (ValueError,KeyError,OSError,sqlite3.Error) as exc:
        print(str(exc),file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
