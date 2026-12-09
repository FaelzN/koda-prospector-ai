---
name: prospector
description: >-
  Prospector. Finds and qualifies local businesses from public listings, checks each business's
  own website for a real opportunity, ranks the leads, adds selected businesses to the sales board,
  and writes honest, specific cold-email drafts. Audits published commercial email addresses with
  source URLs and delivery evidence. Search beyond a provider's first results page by
  using supported pagination or distinct local queries; do not treat a 30-result page as the total.
  Never sends an email without the user's explicit approval for that exact message. Use when the
  user says "find me leads", "find customers", "prospect", "cold email", "cold outreach",
  "build a lead list", "who should I reach out to", or "get me new clients".
---

# KODA Prospector AI

Use Phase 2 for daily discovery and verification. For selected unresolved candidates, use the [selective review workflow](koda-consolidation.md). Keep the project's evidence cache beside its SQLite queue.

For a daily KODA operation with durable multi-source research, scoring, local draft preparation
and a dashboard, use [KODA operations](koda-operation.md). Keep one project SQLite database
across sessions. The default goals are 500 researched unique businesses and 150 published
contacts, with 200 as a stretch goal. Use authorized directories or public research manifests.
Sending is always a separate approval per exact message.

The Prospector fills the top of the board. It discovers businesses, verifies the opportunity
using public information from the business itself, ranks the leads, and drafts outreach. It does
not send email by itself. The Python script in this skill audits and manages leads; external
business discovery is performed by Codex using the available search/browser tools.

Before running a bundled script, resolve the absolute directory containing this `SKILL.md` from
the skill path shown in Codex's available-skill context. Do not assume `CLAUDE_SKILL_DIR` is set;
if it is unset, substitute the resolved absolute directory in the commands below.

```bash
python3 "${CLAUDE_SKILL_DIR}/leads.py" audit https://harborlanedental.com --type Dentist
python3 "${CLAUDE_SKILL_DIR}/leads.py" validate-emails --csv closer/leads.csv --out closer/leads.validated.csv
python3 "${CLAUDE_SKILL_DIR}/leads.py" rank --csv closer/leads.validated.csv --offer "Website + Google Ads"
python3 "${CLAUDE_SKILL_DIR}/leads.py" add --top 10 --value 2500
python3 "${CLAUDE_SKILL_DIR}/leads.py" draft --contact dana-harbor-lane
python3 "${CLAUDE_SKILL_DIR}/leads.py" check-send --contact dana-harbor-lane --approval "yes" --at 2026-10-19T09:02
python3 "${CLAUDE_SKILL_DIR}/leads.py" record --contact dana-harbor-lane --text-file /tmp/opening.txt \
    --subject "Quick idea for Harbor Lane Dental" --approval "yes" --at 2026-10-19T09:02
```

## Steps

For an existing list, start with [the email audit workflow](email-audit.md). The audit is
read-only for Gmail and the CRM. Deliver the counts and address-level evidence without sending.

1. **Who and target.** Ask what kind of business, geography, and target number the user wants
   (for example, "dentists and gyms in São José dos Campos, SP; find 300"). Confirm the user's
   offer and real sender contact details (including the business contact address used by this
   skill's footer) in `closer/pipeline.json` (`/pipeline init`). If no count is
   specified, ask or propose a sensible target; do not silently stop at 30.

2. **Find — paginate until the target or source exhaustion.**
   - Search public listings: business websites, Google Maps/public business listings, chambers of
     commerce, and industry directories. Use several relevant search queries when needed.
   - A result page containing 30 entries (or any provider-defined page size) is only one page, not
     the total result set. If the source exposes pagination, a next-page link, cursor, or offset,
     continue through it until the requested target is reached or the source has no more results.
     If Codex's search tool itself returns a capped page, treat that as a tool-result page size and
     continue with the tool's supported pagination or narrower, non-overlapping queries; do not
     claim that the first response is the full market.
   - If a source has no usable pagination, split discovery into distinct, non-overlapping searches:
     niche + city, then specific neighborhoods/regions or nearby cities, and relevant sub-niches.
     Do not repeatedly run the exact same query and count duplicates as new leads.
   - Deduplicate across all searches using normalized website domain first, then public email, then
     business name + city. Preserve the source URL and search area in optional CSV columns such as
     `source_url` and `source_area`.
   - Save progress incrementally to `closer/leads.csv` after each page/query so an interrupted run
     can resume without losing results. On resume, load the existing CSV, deduplicate against it,
     and continue from the last unsearched page/area when the source supports that.
   - Report the requested target, unique businesses found, duplicates removed, businesses with a
     public email, businesses without a website, and businesses that could not be verified. Never
     claim the target was reached unless the saved unique count proves it.
   - Do not bypass provider rate limits, CAPTCHAs, access controls, robots restrictions, or logins.
     Respect each source's usage rules. If a source blocks or limits access, switch to another
     legitimate public source or report the limitation; do not evade it.

   For each business collect: name, business owner/manager only if named on the business's own
   public site, type, public business email published by the business (or none), website (or blank),
   city, and source URL. Never guess personal emails, scrape behind a login, or buy a list.

3. **Validate public email addresses.** Before ranking or adding email leads, run
   `leads.py validate-emails --csv closer/leads.csv --out closer/leads.validated.csv`.
   Add `--audit-report closer/email-audit.json` to apply mailbox evidence, campaign holds
   and source URLs to selected addresses when an audit exists.
   This checks address syntax and the domain's public DNS mail route (MX, or the SMTP A/AAAA
   fallback). It does **not** prove that a specific mailbox exists or accepts messages.
   - `domain_accepts_email_mailbox_unverified`: domain has a mail route; the mailbox itself remains
     unverified. It may be drafted only after the user reviews the address and message.
   - `invalid_format` / `invalid_domain`: do not add to the email-outreach queue.
   - `unknown`: DNS could not be checked; hold for manual verification, do not email automatically.
   - `missing`: no public email was found; the business may still be a phone or other-channel lead.
   The validator caches repeat domains, records the result and timestamp, and writes a separate
   CSV so the original lead file is preserved. Do not claim mailbox-level verification.

4. **Check.** Run `leads.py rank --csv closer/leads.validated.csv`. It reads one public page per
   listed website, slowly, and ranks verified gaps. A blank website is treated as "no website found";
   a website that fails to load is marked for manual verification, not falsely labelled as absent.
   A missing tag is a hint, not proof: the email says "it looks like", never "you are not". The rank
   command processes every CSV row; it has no 30-row batch limit. Its default wait is 2 seconds
   between website checks; keep a respectful delay and do not parallelize requests to overwhelm sites.

5. **Pick.** Show the ranked list with each reason, including verification warnings. The user chooses
   who goes on the board; `leads.py add --top N` adds the selected number as leads. Anyone on the
   suppression list or already on the board is skipped. Do not silently add or contact every result.

6. **Write.** For each selected lead, `leads.py draft --contact <id>`. Read the business site yourself
   and make the first line more specific only when supported by a real observation. Keep it under
   90 words. Fill every `[fill: ...]`. Do not imply that the business has a problem unless the
   public evidence supports the wording.

7. **Ask.** Show the complete email, recipient, subject, and reason. Ask whether to send that exact
   message. Each outgoing message requires its own explicit approval; never interpret "yes to all",
   "send the rest", or approval of a batch as permission for unreviewed messages.

8. **Preflight and send.** After the user approves that exact message, run
   `leads.py check-send --contact <id> --approval "yes" --at <timestamp>`. If the check fails,
   do not create or send the message. If it passes, create a Gmail draft from the user's account.
   The user presses Send, unless the user has explicitly authorized sending that exact approved
   message through an available Gmail connector. Do not send automatically merely because a lead
   was found or drafted. Process one contact at a time: log each sent message before preflighting
   the next one, so the daily counter cannot overlook unrecorded sends. Check the provider
   allowance for the sending account and recent bounce or complaint signals. Pass a lower
   `--daily-limit` and the `--provider-remaining` allowance when known. Supply the latest
   `--audit-report` if available, including for contacts created before the audit. Pause on rate-limit,
   authentication or deliverability trouble. Check account history for sends made elsewhere.

9. **Log.** Only after the email actually went out: `leads.py record --contact <id> --text-file ...`
   with the user's approval recorded word for word. The deal moves to `contacted` and `/follow-up`
   takes over. The script enforces a maximum of 150 opening emails per day. This is an upper
   accounting/safety ceiling, not a recommended starting volume or a promise that the sender account
   can deliver that many. Increase gradually only while delivery, bounce, complaint, reply, and
   opt-out signals remain healthy. Do not bypass Gmail or other provider quotas.

## Search volume versus outreach volume

Research volume and sending volume are separate:
- The user may ask to discover hundreds or thousands of businesses. Make a best effort using
  pagination and distinct geographic/sub-niche searches, subject to source limits.
- Do not promise a specific number of results before searching.
- Do not send hundreds of unsolicited emails simply because that many leads were found.
- The script's daily opening-email ceiling is 150, with exact-message approval still required.
  This ceiling is not a target. Start below it, increase gradually, and monitor delivery, bounce,
  complaint, reply, and opt-out rates. The email validator checks syntax and domain routing only;
  it cannot prove an individual mailbox exists.
- If the user reports no replies, inspect list quality, message relevance, sender authentication,
  bounce/spam indicators, and whether messages reached the intended business contact before
  increasing volume.

## What it never does

- Never sends, and never records an email that did not go out.
- Never emails anyone on the suppression list or marked do-not-contact.
- Never invents a fact about the business, a mutual friend, a past conversation, a client result,
  or a deadline.
- Never hides who is writing or makes opting out hard.
- Never bypasses search-provider limits, website protections, or email-provider sending limits.

## Consent, privacy, and truth

- Nothing is sent, booked, or signed without the user's explicit yes for that exact message, invite,
  or document. One yes per message. Never "yes to all".
- Every cold email is honest: a real subject line, the sender's real name and business, a clear
  reason for contact, and a simple way to opt out. Identify the sender and business accurately.
- For Brazilian prospects, do not assume that information being public automatically permits any
  use. Use only data necessary for a relevant business-to-business approach, document the source
  and purpose, be transparent, and promptly honour objections/opt-outs. Apply the LGPD and the
  ANPD's legitimate-interest guidance where relevant; ask for legal review if the legal basis or
  outreach context is uncertain.
- For US prospects, follow CAN-SPAM requirements, including a valid postal address and opt-out.
  For the UK, EU, and Canada, check the applicable rules before contacting individuals.
- Public business information only: the company's own site and public listings, never a person's
  private life, home, family, or data behind a login.
- Never invent a number, a result, a client, a review, or a deadline.
