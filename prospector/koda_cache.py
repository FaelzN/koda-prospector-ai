"""Cache de evidências HTTP públicas, independente do veredito de vínculo."""
from contextlib import closing
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

import email_audit as mail
import koda_discovery as discovery


class EvidenceCache:
    def __init__(self, path, ttl=86400, refresh=False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.ttl, self.refresh = ttl, refresh
        self.hits = 0
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS evidence (
                    url TEXT, html INTEGER, final TEXT, content TEXT, fetched REAL,
                    PRIMARY KEY (url,html))""")
                db.execute("DELETE FROM evidence WHERE fetched < ?", (time.time() - max(ttl, 86400) * 2,))

    def fetch(self, url, host, rules, pace, *, html_only=True):
        key = discovery.normalized_url(url)
        if not key or not self.ttl:
            return mail.retrieve(url, host, rules, pace, html_only=html_only)
        if not rules(url):
            raise ValueError("Disallowed by robots.txt")
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            if not self.refresh:
                row = db.execute("SELECT final,content FROM evidence WHERE url=? AND html=? AND fetched>=?",
                                 (key, html_only, time.time()-min(self.ttl, 3600 if not html_only else self.ttl))).fetchone()
                if row and mail.host_key(row[0]) == host and rules(row[0]):
                    self.hits += 1
                    return row
            final, body = mail.retrieve(url, host, rules, pace, html_only=html_only)
            with db:
                db.execute("INSERT OR REPLACE INTO evidence VALUES (?,?,?,?,?)",
                           (key, html_only, final, body, time.time()))
            return final, body

    def crawl(self, url, observer=None):
        return mail.crawl(url, observer=observer, fetch=self.fetch)
