# FABMAN MCP - SPEC

An MCP server over Fabman and Ecomail, so the FabLab team can ask Claude "who has a JIC membership tomorrow" or
"tag the non-members in Ecomail" without one-off scripts and without API keys on anyone's laptop.

Status: phase 1 is built in this folder (see README.md), not deployed yet. Written 2026-11-12 after a month of doing the same jobs by hand: the ADŘ
graduates report, the non-member campaign (tagging 415 contacts, segment, draft), the Made in FabLab reports and
the JIC power-outage notice to 141 members.

<br>

# PHASES

1. **Read-only, shared token.** The aggregate tools below, one long random token in the `Authorization` header,
   Claude Code only. A leaked token shows counts, nothing about a person. Decided 2026-11-12: no OAuth while testing.
2. **Sign-in and writes.** OAuth through the team's Microsoft accounts (fablabbrno.cz is on Office 365; claude.ai
   connectors register themselves by Dynamic Client Registration, a static header is beta there), a server-side
   allowlist of who may read and who may write, then the write tools and the signed export link. No write tool
   ships on the shared token.

<br>

# PRINCIPLE: NO PERSONAL DATA IN THE CHAT

Everything a tool returns is read by the model. A member's name, e-mail, phone or the fact that a named person
visited the workshop on a given day must not reach it. Three layers, each of which works without the others:

1. **Structure - the real gate.** Every tool response passes an allowlist of fields (counts, Fabman ids, package
   and machine names, dates, campaign stats). Anything not on the list is dropped by the server before the response
   is built. Tools work on member ids internally and return aggregates by default.
2. **Presidio - the safety net.** Every response is run through `presidio-analyzer` (the official
   `microsoft/presidio` packages from PyPI, pinned) before it leaves the server. A hit is masked with
   `presidio-anonymizer` and logged as an allowlist bug, field name only, never the value. If the analyzer fails or
   times out, the response is not sent (fail closed). Pattern recognisers (e-mail, phone, IBAN, IP) are reliable;
   the default name model is English and misses Czech names, so it is a net, not the gate. Built: every Fabman
   member's first and last name is a deny-list recogniser, rebuilt with the cache, with the small multilingual
   `xx_ent_wiki_sm` model behind it. Package and machine names are a vocabulary the name check skips.
3. **Out of band when data is really needed.** Phone numbers for an SMS round, a CSV for a mailing: the tool
   returns a count and a signed download link (single use, 15 minutes, `SECRET_KEY` HMAC like the project-story
   opt-out). The person opens it in the browser; the file never passes through the model.

The `cc-plugin-privacy` hook on Jan's machine guards what leaves the laptop; it does not cover a remote MCP used
from claude.ai or the phone, which is why the gate lives on the server.

<br>

# TOOLS

Read, aggregates only (phase 1, built - `list_resources` was added, campaign stats stay with the Ecomail MCP):

| Tool | Returns |
|---|---|
| `list_packages` | package id, name, active member count |
| `members_with_package(packages, on_date)` | count per package, count with e-mail / phone, overlap |
| `activity(resources or category, from, to)` | sessions, unique members, hours, by machine and week |
| `package_cohort(package, exclude_since)` | the ADŘ-style funnel: came after, last year, last 3 months, active package |
| `newsletter_segments` | Fabman-based status counts (active / inactive / non-member, visited in a year) |

Write (phase 2), always two steps - a call without `confirm` is a dry run that returns the count and a preview, a call with
`confirm=<token from the dry run>` acts. The token expires in 10 minutes and is bound to the exact selection:

| Tool | Does |
|---|---|
| `ecomail_tag(selection, tag, list_id)` | adds a tag to the selected members' contacts in one list, never other lists |
| `ecomail_draft_campaign(segment, template)` | creates a draft; sending stays in the Ecomail editor |
| `send_notice(selection, subject, text)` | transactional e-mail to each member separately, also to unsubscribed (service notice) |
| `export_contacts(selection, fields)` | the signed CSV link from layer 3 |

`selection` is the same object everywhere: packages, valid on a date, optional resource activity window, optional
exclude list (staff ids such as 253271). It is resolved on the server; the model never sees the member list.

<br>

# LIMITS AND CACHE

Fabman has ~4 200 members. The server keeps members with `memberPackages`, packages and resources in memory and
refreshes every 15 minutes, or on demand with `refresh=true`. Resource logs are fetched per query and cached per
window for an hour. Ecomail list reads page by 1 000.

<br>

# HOSTING AND ACCESS

A Railway service of its own in `fablab-courses-bridge`, root `/fabman-mcp` (not `/mcp` - a folder of that name
shadows the `mcp` Python package), secrets as `${{fablab-scheduler.X}}`
references like `stories/`. Streamable HTTP transport.

Access: only the FabLab team, by the phases above. Every call is written to an audit log: tool,
caller, counts, confirm token - no personal data.

<br>

# OPEN QUESTIONS

- Phase 2: who registers the app in Microsoft Entra, and who is on the write allowlist besides Jan.
- Does `send_notice` need a hard cap (e.g. 300 recipients) beyond the confirm step?
- Machines without power metering (Speedy 300 on JIC) report all time as idle, so "active minutes" is 0 for
  them - `stories/` asks only after 20 active minutes and therefore never asks JIC laser users.
- The `data-privacy-stack/presidio` repository was suggested; not checked - use the official packages unless it
  turns out to add something specific.
