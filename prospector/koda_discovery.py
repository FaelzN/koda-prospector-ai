"""Official-domain discovery with corroboration and bounded public lookups."""
from html.parser import HTMLParser
import json
import os
import re
import time
import unicodedata
from urllib import parse, error, request

import email_audit as mail

SOCIAL = {"instagram.com","facebook.com","linkedin.com","tiktok.com","youtube.com","x.com",
          "linktr.ee","wa.me","whatsapp.com","beacons.ai"}
DIRECTORY = {"doctoralia.com.br","dentmap.com.br","solutudo.com.br","apontador.com.br","waze.com",
             "cylex.com.br","econodata.com.br","cnpj.biz","openstreetmap.org","cnes2.datasus.gov.br",
             "planetabrasileiro.com","universobr.com.br","guiapj.com.br",
             "localdir.com.br","directindex.org","findglocal.com","locaisdobrasil.com.br",
             "openalfa.com","nowaiting.com","multilocal.com.br","benditoguia.com.br","cebes.com.br",
             "acheibemaqui.com","todosnegocios.com","agendarconsulta.com","casadosdados.com.br",
             "metroa.com.br","brazilguide.net","guiasaudebrasil.com.br","ondefica.com.br",
             "serasaexperian.com.br","cualbondi.com","saudecidade.com"}
GENERIC = set("clinica clinicas centro instituto consultorio odontologia odontologica odontologico dentaria dental "
              "dentalclinic dentista dentistas odonto avancada especializada especialidades integrada dra dr doutor "
              "doutora implante implantes ortodontia e de da do sao paulo curitiba porto alegre belo horizonte "
              "rs pr mg sp ltda sorriso saude".split())
NO_SITE = re.compile(r"\b(?:n[aã]o (?:temos|possu[ií]mos) (?:um )?site|sem site (?:oficial|pr[oó]prio))\b",re.I)
STREET = {"r":"rua","av":"avenida","al":"alameda","rod":"rodovia","pca":"praca","tr":"travessa",
          "dr":"doutor","dra":"doutora","prof":"professor"}
INVALID = re.compile(r"\b(?:404|410)\b|cross site|official host|invalid official site url|not html",re.I)
DNS = re.compile(r"getaddrinfo|name resolution|nodename|no such host|name or service not known",re.I)
last_search = {}


def fold(value):
    return " ".join(re.findall(r"[a-z0-9]+","".join(c for c in unicodedata.normalize("NFKD",(value or "").lower())
                                                     if not unicodedata.combining(c))))


def address(value):
    tokens = fold(value).split()
    return " ".join(STREET.get(t,t) for t in tokens)


def normalized_url(raw):
    raw = (raw or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return ""
    if "://" not in raw:
        raw = "https://"+raw
    try:
        info = parse.urlsplit(raw)
        host = (info.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if not host or "." not in host or info.scheme not in {"http","https"} or info.username or info.password:
            return ""
        if info.port not in {None,80,443}:
            return ""
        # A query can identify a real contact page. Remove only known tracking parameters.
        params = [(key,value) for key,value in parse.parse_qsl(info.query,keep_blank_values=True)
                  if not key.lower().startswith("utm_") and key.lower() not in {"fbclid","gclid","ref"}]
        netloc = host if info.port is None else f"{host}:{info.port}"
        path=parse.quote(info.path or "/",safe="/%:@!$&'()*+,;=-._~")
        return parse.urlunsplit((info.scheme,netloc,path,parse.urlencode(params),""))
    except (ValueError,UnicodeError):
        return ""


def matches_host(host, rules):
    return any(host == value or host.endswith("."+value) for value in rules)


def url_kind(raw):
    url = normalized_url(raw)
    if not url:
        return "invalid" if raw else "missing", ""
    info = parse.urlsplit(url)
    host = mail.host_key(url)
    if (host in {"maps.app.goo.gl","maps.google.com","maps.google.com.br","goo.gl","maps.me"}
            or matches_host(host,{"google.com","google.com.br"}) and info.path.startswith("/maps")):
        return "map",url
    if matches_host(host,SOCIAL):
        return "social",url
    if matches_host(host,DIRECTORY):
        return "directory",url
    if matches_host(host,{"google.com","google.com.br","bing.com","duckduckgo.com"}):
        return "search",url
    return "candidate",url


class Headings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.heading = 0
        self.text = []
        self.labels = []
        self.tels = []

    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag in {"script","style","template","noscript"}:
            self.hidden+=1
        if tag in {"title","h1","h2"}:
            self.heading+=1
        if a.get("property") in {"og:site_name","og:title"} and a.get("content"):
            self.labels.append(a["content"])
        if tag=="a" and (a.get("href") or "").startswith("tel:"):
            self.tels.append(a["href"][4:])

    def handle_endtag(self, tag):
        if tag in {"script","style","template","noscript"} and self.hidden:
            self.hidden-=1
        if tag in {"title","h1","h2"} and self.heading:
            self.heading-=1

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)
            if self.heading:
                self.labels.append(data)


def phone(value):
    number=re.sub(r"\D","",value or "")
    return number[-11:] if len(number) in {11,13} else number[-10:] if len(number) in {10,12} else ""


def name_tokens(value):
    return [w for w in fold(value).split() if w not in GENERIC and (len(w)>=3 or w.isdigit())][:3]


def name_in_host(name,target):
    tokens=name_tokens(name)
    label=mail.host_key(target).split(".")[0].replace("-","")
    brand="".join(tokens)
    pair="".join(tokens[:2])
    return ((len(brand)>=5 and brand in label) or (len(tokens)>1 and len(pair)>=7 and pair in label)
            or any(len(t)>=5 and t in label for t in tokens))


def corroboration(row, target, documents, catalog, reviewed=False):
    tokens = name_tokens(row["name"])
    if not tokens or not documents:
        return []
    # Keep identifying tokens before long service/location suffixes in a listing name.
    brand = "".join(tokens)
    host_exact=name_in_host(row["name"],target)
    text,labels,tels = [],[],[]
    for parser in documents:
        text.extend(parser.text)
        labels.extend(parser.labels)
        tels.extend(parser.tels)
    title = fold(" ".join(labels))
    body = fold(" ".join(text))
    def enough(string):
        words=set(string.split())
        if len(tokens)==1:
            return len(tokens[0])>=4 and (tokens[0] in words or brand in "".join(string.split()))
        return sum(w in words for w in set(tokens))>=min(2,len(set(tokens))) or brand in "".join(string.split())
    brand_title=enough(title)
    brand_body=enough(body)
    city=fold(row.get("city"))
    city_match=bool(city and len(city)>=4 and f" {city} " in f" {body} ")
    phone_key=phone(row.get("phone"))
    if phone_key:
        tels.extend(re.findall(r"(?:\+?55[\s.-]*)?\(?\d{2}\)?[\s.-]*\d{4,5}[\s.-]*\d{4}", " ".join(text)))
    same_phone=bool(phone_key and phone_key in {phone(t) for t in tels})
    street=re.split(r"\b(?:sala|bloco|andar|conjunto|loja)\b",address(row.get("address")),1)[0].strip()
    addr_tokens=street.split()
    same_address=bool(len(addr_tokens)>=3 and any(t.isdigit() for t in addr_tokens)
                      and f" {street} " in f" {address(' '.join(text))} ")
    if (host_exact or reviewed or catalog and same_phone and same_address and brand_title) and \
            (same_phone or same_address) and (brand_title or brand_body):
        return [x for x,yes in (("marca publicada",True),("telefone",same_phone),("endereço",same_address)) if yes]
    label=mail.host_key(target).split(".")[0].replace("-","")
    distinctive=len(tokens)>1 or label==brand or any(label in {brand+word,word+brand} for word in GENERIC)
    if (host_exact or reviewed) and brand_title and city_match and (catalog or distinctive or reviewed):
        return ["marca no título","município publicado"]
    if catalog and brand_title and host_exact:
        return ["domínio do cadastro","marca no título","marca no domínio"]
    return []


def provider_candidates(row, settings):
    endpoint=settings.get("endpoint")
    if not endpoint:
        return []
    if settings.get("authorized") is not True or not settings.get("provider"):
        raise ValueError("Configure explicit authorization and identify the search provider.")
    endpoint=normalized_url(endpoint)
    if not endpoint.startswith("https://"):
        raise ValueError("Search provider must use HTTPS.")
    query=" ".join(str(row.get(k) or "") for k in ("name","city","address")).strip()
    url=endpoint+("&" if "?" in endpoint else "?")+parse.urlencode({"q":query})
    headers={"Accept":"application/json","User-Agent":"KodaProspector/2.0"}
    if settings.get("token_env"):
        token=os.environ.get(settings["token_env"])
        if not token:
            raise ValueError("Search provider token is unavailable.")
        headers["Authorization"]="Bearer "+token
    class Stay(request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):
            return None
    key=settings["provider"]
    interval=max(1,float(settings.get("interval_seconds",2)))
    time.sleep(max(0,last_search.get(key,0)-time.monotonic()))
    try:
        with request.build_opener(Stay()).open(request.Request(url,headers=headers),timeout=12) as res:
            data=json.loads(res.read(500_000))
    except error.HTTPError as exc:
        if exc.code==429:
            retry=(exc.headers.get("Retry-After") or "").strip()
            try:
                seconds=int(retry)
            except ValueError:
                from datetime import datetime, timezone
                from email.utils import parsedate_to_datetime
                try:
                    seconds=(parsedate_to_datetime(retry)-datetime.now(timezone.utc)).total_seconds()
                except (TypeError,ValueError):
                    seconds=60
            # Stop API lookups in this process, without delaying unrelated site auditing.
            settings["_paused"]=True
            settings["_retry_until"]=time.time()+max(1,seconds)
        raise
    finally:
        last_search[key]=time.monotonic()+interval
    if not isinstance(data,dict) or not isinstance(data.get("items"),list):
        raise ValueError("Search provider response requires an items array.")
    return data["items"]


def resolve(row, settings, crawl):
    empty={"pages":[],"issues":[],"sources":[]}
    kind,initial=url_kind(row.get("website"))
    key=f'{row.get("identity_namespace","")}:{row.get("source_id","")}'
    entry=settings.get("candidates",{}).get(key) or settings.get("candidates",{}).get(row["name"]) or {}
    provided=[{**x,"origin":x.get("origin") or "search"} for x in entry.get("results",[]) if isinstance(x,dict)]
    reviewed_initial=next((x for x in provided if x.get("first_party_attested") is True
                           and normalized_url(x.get("url"))==initial),{})
    candidates=[{"url":initial,"source_url":row.get("source_url",""),**reviewed_initial,"origin":"catalog"}] if kind=="candidate" else []
    candidates.extend(provided)
    outcomes=[]
    search_error=""
    searched=bool(entry.get("searched"))
    found=set()
    metrics={"pages_attempted":0,"pages_read":0,"dns_failures":0,"invalid_links":int(kind=="invalid")}
    if kind not in {"missing","candidate"}:
        outcomes.append({"url":initial or row.get("website",""),"kind":kind,"status":"reference","origin":"catalog"})
    chosen=None
    def try_candidates(pool):
        nonlocal chosen
        for item in pool:
            ck,target=url_kind(item.get("url"))
            if ck!="candidate":
                metrics["invalid_links"]+=int(ck=="invalid")
                outcomes.append({"url":target or item.get("url"),"kind":ck,"status":"reference","origin":item["origin"]})
                continue
            identity=target.rstrip("/")
            if identity in found or len(found)>=settings.get("max_candidates",3):
                continue
            reviewed=item["origin"]!="provider" and item.get("first_party_attested") is True
            if item["origin"]!="catalog" and not reviewed and not name_in_host(row["name"],target):
                outcomes.append({"url":target,"kind":"candidate","status":"weak_affiliation","origin":item["origin"]})
                continue
            found.add(identity)
            documents=[]
            captured=[]
            def observe(url,html):
                parser=Headings()
                parser.feed(html)
                documents.append(parser)
                captured.append((url,html))
            site=crawl(target,observer=observe)
            metrics["pages_attempted"]+=site.get("pages_attempted",len(site["pages"]))
            metrics["pages_read"]+=len(site["pages"])
            metrics["dns_failures"]+=sum(bool(DNS.search(x)) for x in site["issues"])
            metrics["invalid_links"]+=sum(bool(INVALID.search(x)) for x in site["issues"])
            reasons=corroboration(row,target,documents,item["origin"]=="catalog",reviewed)
            proof=item.get("reviewed_contact") or {}
            checked_url=normalized_url(proof.get("url"))
            matching=(bool(phone(row.get("phone"))) and phone(row.get("phone"))==phone(proof.get("phone"))) or (
                bool(address(row.get("address"))) and address(row.get("address"))==address(proof.get("address")))
            if (site["pages"] and reviewed and normalized_url(item.get("source_url")) and matching
                    and mail.host_key(checked_url)==mail.host_key(target)):
                reasons=reasons or ["página oficial corroborada em revisão","telefone ou endereço idêntico"]
                public=proof.get("email","").lower()
                if (mail.ADDRESS.fullmatch(public) and not mail.OTHER_ROLE.search(public.split("@")[0])
                        and not mail.PLACEHOLDER.search(public.split("@")[1])):
                    site["sources"].append({"email":public,"url":checked_url,"placement":"reviewed_official_page"})
            result={"url":target,"kind":"candidate","origin":item["origin"],"source_url":item.get("source_url"),
                    "status":"confirmed" if reasons else "unconfirmed" if site["pages"] else "unavailable",
                    "signals":reasons,"pages":site["pages"],"issues":site["issues"]}
            outcomes.append(result)
            if reasons:
                chosen=(result,site,captured)
                return
    try_candidates(candidates)
    if not chosen and settings.get("endpoint") and not settings.get("_paused") and len(found)<settings.get("max_candidates",3):
        searched=True
        try:
            try_candidates([{**x,"origin":"provider"} for x in provider_candidates(row,settings) if isinstance(x,dict)])
        except (ValueError,OSError) as exc:
            search_error=str(exc)
    no_site=entry.get("absence") or {}
    # Search silence never proves that a business has no site.
    explicit=(bool(no_site.get("source_url")) and url_kind(no_site["source_url"])[0]=="social"
              and no_site.get("official_profile_verified") is True and bool(NO_SITE.search(no_site.get("quote",""))))
    evidence={"original_kind":kind,"original_url":initial,"outcomes":outcomes,
              "searched":searched,"search_error":search_error,"sites_found":len(found),
              "metrics":metrics,"official_source":None,"provider":settings.get("provider"),
              "provider_retry_until":settings.get("_retry_until")}
    if chosen:
        selection,site,captured=chosen
        evidence.update(status="confirmed",official_source=selection)
        return evidence,site,captured
    if explicit and not found:
        evidence.update(status="no_site_confirmed",absence=no_site)
    else:
        evidence["status"]="unconfirmed" if any(x.get("status")=="unconfirmed" for x in outcomes) else \
            "unavailable" if found else "not_found" if searched and not search_error else "search_pending"
    return evidence,empty,[]
