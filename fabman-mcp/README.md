# FABMAN MCP

An MCP server that answers questions about FabLab Brno members in numbers: who holds which package on a day,
how busy the machines were, what academy graduates did afterwards, how the newsletter list splits against Fabman.
Claude calls it instead of somebody writing a one-off script with the API keys on a laptop.

**It never returns a name, an e-mail address or a phone number.** Why and how is in [SPEC.md](SPEC.md); this is
phase 1 of it - read-only tools behind one shared token.

<br>

# TOOLS

| Tool | Answers |
|---|---|
| `list_packages` | packages with ids and how many active members hold each today |
| `list_resources` | machines and doors with ids |
| `members_with_package` | how many members hold any of the given packages on a day, with e-mail / phone on file |
| `activity` | sessions, unique members and hours in a window of up to 92 days, by resource and week |
| `package_cohort` | after a course package ended: came back, in the last year, in the last 3 months, has a package today |
| `newsletter_segments` | the Ecomail newsletter list against Fabman: active members, inactive members, non-members |

<br>

# PRIVACY GATE

Every tool is registered through `tool()` in **server.py**, which sends its result through `gate()` in **gate.py**:

1. Only the fields in `ALLOWED_KEYS` survive. A new field has to be added there on purpose.
2. Every string is checked by Presidio for e-mails, phones, IBANs, IPs, birth numbers and people's names. Names are
   caught by a list of every Fabman member's first and last name, rebuilt on each cache refresh, with a small
   multilingual NER model behind it. A hit is replaced with `[skryto]` and logged with the field name, never the value.
3. Package and machine names and the fixed notes are a vocabulary the name check skips - a printer is called
   "Prusa Lucia". They still get the e-mail and phone check.
4. If the gate raises, the tool returns an error and no data. Fabman and Ecomail error bodies and tracebacks never
   reach the model either.

`pytest test_gate.py` covers it with made-up people.

<br>

# CACHE

Members, packages and resources are read from Fabman once and kept for `MCP_CACHE_MINUTES`; `refresh=true` on a tool
reloads them. Session logs are kept per window for `MCP_LOGS_CACHE_MINUTES`. The first call after a start takes
about 20 seconds.

<br>

# ENVIRONMENT VARIABLES

| Variable | | |
|---|---|---|
| `MCP_TOKEN` | required | the shared token, at least 32 characters; the server does not start without it |
| `FABMAN_API_KEY` | required | read access is enough |
| `ECOMAIL_API_KEY` | for `newsletter_segments` | |
| `ECOMAIL_NEWSLETTER_LIST_ID` | 9 | the FabLab Brno list |
| `MCP_CACHE_MINUTES` | 15 | |
| `MCP_LOGS_CACHE_MINUTES` | 60 | |
| `MCP_MAX_ACTIVITY_DAYS` | 92 | |
| `PORT` | 8000 | set by Railway |

<br>

# RAILWAY

A service of its own in `fablab-courses-bridge`, root `/fabman-mcp`, start command `python server.py`
(new services build with Railpack, which ignores nixpacks.toml), healthcheck path `/health`. Secrets as references
to the scheduler: `${{fablab-scheduler.FABMAN_API_KEY}}`, `${{fablab-scheduler.ECOMAIL_API_KEY}}`.

<br>

# CONNECTING CLAUDE CODE

```
claude mcp add --transport http fabman https://<service>.up.railway.app/mcp --header "Authorization: Bearer ${FABMAN_MCP_TOKEN}"
```

Keep the token in an environment variable, not in a committed file. Rotating it is a change of `MCP_TOKEN` on Railway.
