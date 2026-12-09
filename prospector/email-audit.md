# Email audit

1. Load the intended CSV and CRM. When a website is missing, outdated or redirects to a different holder, search the company name and city. Confirm the official domain against the business name and contact details. Pass confirmed replacements via `--official-sites`, a JSON object keyed by the exact CSV company name.
2. Use the requested Gmail account in read-only mode. Search matching sent messages, delivery notices and verified replies, using pagination. Read full delivery diagnostics including inner SMTP responses. A 550 can wrap a mailbox-full 552. Record the original recipient, timestamp, evidence link and diagnostic. Use `reply` for a genuine reply from the exact address and `delivered` for an explicit delivery receipt. A sent message without a bounce is inconclusive. The audit uses no SMTP probes or test sends.
3. Run the audit with separate inputs and output. The crawler follows official same-site contact and institutional links and reads public text, footers and mailto links. It respects robots rules, spaces requests and records unavailable pages. Never create an address from a naming pattern. Keep only exact published addresses with an evidenced link to the business.
4. Reuse the JSON with `--previous` in later audits. Keep each source while deduplicating addresses and known Gmail aliases. Cross-check address and business history against the CRM and Gmail before selecting prospects. Treat a new address at an already contacted clinic as a follow-up review. For selected addresses, pass `--audit-report` to `validate-emails` before ranking to carry over the evidence and campaign holds.

```bash
python3 leads.py audit-emails --csv closer/leads.csv --crm closer/pipeline.json \
  --evidence gmail-evidence.json --out closer/email-audit.json
```

Optional inputs are `--official-sites confirmed-sites.json` and `--previous earlier-audit.json`. Evidence is an array of objects with `email`, `kind` (`sent`, `bounce`, `reply` or `delivered`), `date` (ISO 8601 with offset), `url` and `diagnostic` for bounces. Export only audit-relevant fields.

| Classification | Evidence |
| --- | --- |
| Verified | Genuine exact-address reply or explicit delivery receipt without later contradictory evidence or currently invalid DNS. |
| Published | The business published the exact address and the domain has a route. Individual mailbox unconfirmed. |
| Invalid | Invalid syntax, definitive nonexistent mailbox or domain, or no mail route. |
| Inconclusive | Missing publication or route, policy rejection, or an unclear result. |
| Temporary failure | Mailbox full, timeout, connection failure or temporary SMTP response. |

Report distinct addresses, exact public findings, new addresses versus the input, all five classifications, and the review count (inconclusive plus temporary). Preserve source URLs and validation timestamps. Report website coverage and access problems.

For future outreach, keep the 150 opening maximum, lower it based on account allowances and sending performance, and use exact-message approval. Recalculate remaining provider capacity using traffic from the whole sending account. Hold temporary and inconclusive delivery failures for review. A DNS-only address still requires address and message review.
