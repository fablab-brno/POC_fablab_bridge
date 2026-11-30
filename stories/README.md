# FABLAB PROJECT STORIES SCHEDULER

Asks members what they made on a machine, for the success stories on Made in FabLab.

On workdays at 9:00 Prague time it reads machine sessions that ended since midnight of the previous workday
(Monday: since Friday) from Fabman (`/resource-logs`) and picks members whose session on a watched machine lasted
at least `PROJECT_STORIES_MIN_MINUTES` (idle time left out). Each of them gets one email through the bridge
(`POST /project-story`) about their longest session, at most once per
`PROJECT_STORIES_COOLDOWN_DAYS`. The date of the last question is kept in the member's Fabman metadata
(`project_story_asked_at`), so the scheduler needs no database and a re-run never asks twice. The email carries
a signed opt-out link (`/project-story/opt-out` on the bridge); a click sets `project_stories_opt_out` in the same
metadata and the member is never asked again. Newsletters and other FabLab emails are not touched.

The email never shows the internal Fabman name of a machine. **machines.py** maps each resource id to a category
in the Czech 6th case and in English ("na laseru" / "on the laser cutter"); a machine missing there reads
"na jednom ze strojů". Add a new machine there. Doors, entrances, the key locker and test devices are in
`NEVER_ASK` and are skipped even if listed in `PROJECT_STORIES_RESOURCES`.

The email is an Ecomail transactional template with a link to a Google Form and reply-to set to a person,
so members can either fill the form or just answer the email.

It is a Railway cron service of its own, separate from `scheduler/` - stop it without touching the training
and booking tasks.

<br>

# FIRST RUN
1. Deploy with `SCHEDULED_TASK=list_resources` and read the log: machine and machine-type ids.
2. Set `PROJECT_STORIES_RESOURCE_TYPES` and/or `PROJECT_STORIES_RESOURCES`, switch to `SCHEDULED_TASK=project_stories`.
   `PROJECT_STORIES_DRY_RUN` is on by default: the log says who would be asked, nothing is sent or written.
3. Optionally `TEST_USER=<member id>` and dry run off, to send one real email to yourself.
4. Dry run off, `TEST_USER` removed, and `PROJECT_STORIES_SEND_EMAILS=true` on the bridge.

<br>

# DEPLOYMENT
Railway cron service with root directory `stories/`, schedule `0 7,8 * * 1-5` (UTC). Only the run that lands on
9:00 in Prague sends, the other one exits - so it stays 9:00 in summer and winter time. Start command
`python run.py` (set on the Railway service; Railpack ignores **nixpacks.toml**).

<br>

## ENV VARIABLES:

Scheduler (this service):
* FABMAN_API_KEY: same value as in `scheduler/` (incl. `Bearer `)
* RAILWAY_API_URL: URL of bridge service
* CRONJOB_TOKEN: verification token for scheduler service
* SCHEDULED_TASK: `project_stories` (default) or `list_resources`
* PROJECT_STORIES_RESOURCE_TYPES: comma separated Fabman resource type ids (e.g. all 3D printers)
* PROJECT_STORIES_RESOURCES: comma separated Fabman resource ids
* PROJECT_STORIES_EXCLUDE_MEMBERS: comma separated member ids or e-mail addresses never asked (staff, people who
  replied they don't want these e-mails - they stay on the FabLab newsletters)
* PROJECT_STORIES_MIN_MINUTES: minimal active session length, default 20
* PROJECT_STORIES_COOLDOWN_DAYS: default 30
* PROJECT_STORIES_SEND_HOUR: hour (Prague) of the sending run, default 9; `any` sends on every run, weekends too (tests)
* PROJECT_STORIES_DRY_RUN: default `true` - log only
* TEST_USER: only this member's sessions

Bridge:
* ECOMAIL_TEMPLATE_ID_PROJECT_STORY: Ecomail transactional template
* PROJECT_STORIES_SEND_EMAILS: (boolean) default `false` - the bridge answers 503 and sends nothing
* PROJECT_STORIES_REPLY_TO: where replies go
* PROJECT_STORIES_FROM_NAME: sender name, default `Honza z FabLabu Brno`
* PROJECT_STORIES_SUBJECT: default `Co jsi vyrobil/a {na_stroji}?` (`{na_stroji}` and `{resource}` are replaced)
* PROJECT_STORIES_FORM_URL: Google Forms pre-filled link; `{email}`, `{member_id}`, `{resource}` and `{date}` are replaced
* PROJECT_STORIES_PUBLIC_URL: base of the opt-out link, default `https://$RAILWAY_PUBLIC_DOMAIN`

Template merge tags: `*|NA_STROJI|*`, `*|ON_MACHINE|*`, `*|FIRST_NAME|*`, `*|RESOURCE|*`, `*|USED_ON|*`, `*|DURATION_MINUTES|*`, `*|FORM_URL|*`, `*|OPT_OUT_URL|*`.

<br>

# WEEKLY REPORT

`SCHEDULED_TASK=usage_report` (**usage_report.py**) sends one email every Monday at 8:00 Prague time about last
week (Monday to Sunday), drawn as tiles and bars built from tables (email clients run no scripts and Outlook draws
no CSS charts). It opens with three tiles (people on a Tour, hours and people on machines, each against the week
before) and a funnel over the last `REPORT_FUNNEL_WEEKS` weeks: people checked in on a Tour -> of them with a Fabman
account -> of them who started a paid package on or after their Tour. A person is the Reenio customer who booked;
their e-mail is read from Reenio (`/customer/{id}`) only to find them in Fabman, in memory, and the email shows the
three counts. Then last week: people checked in on a Tour and on První projekty in Reenio and machine trainings
completed in Fabman (ClassMarker writes them there). Then paid memberships: members holding each kind of paid package
(Učedník JIC, Učedník KUMST, Učedník JIC & KUMST, then Mistr and Tovaryš with JIC and KUMST together - the first
word of the Fabman name) on Sunday, how many joined and
left during the week, and day passes (Jednodenní přístup) sold. Then machine usage: hours and sessions per machine
category and per machine, and how many people used them, split by Fabman packages into paying members, the team with
lecturers and everybody else. **Numbers only** - no name, e-mail or
member id, because it goes to people outside Fabman. Machines are the ones in **machines.py**; doors and test
devices are left out. A session belongs to the week it started in. A session longer than
`REPORT_MAX_SESSION_HOURS` in which the machine worked less than half the time (Fabman idle time) was left logged
in and is counted, not
added to the hours.

It runs as a Railway cron service of its own with the same root `stories/`, schedule `0 6,7 * * 1` (UTC), start
command `python run.py`. Only the run that lands on 8:00 in Prague sends.

* FABMAN_API_KEY, ECOMAIL_API_KEY: references to the bridge / scheduler variables
* SCHEDULED_TASK: `usage_report`
* REPORT_RECIPIENTS: comma separated e-mail addresses
* REPORT_FROM_EMAIL: a sender verified in Ecomail (the bridge's `MAIL_USERNAME`)
* REPORT_FROM_NAME: default `FabLab Robot`
* REPORT_MEMBER_PACKAGES: package ids of paid memberships (Mistr, Učedník, Tovaryš, Jednodenní přístup)
* REPORT_INTERNAL_PACKAGES: package ids of the team (wins over a paid package)
* REPORT_LECTOR_MEMBERS: member ids of lecturers who log in for members' projects (counted with the team)
* REENIO_API_KEY: the Reenio admin key (same value as on `metrics` in fablab-metrics)
* REPORT_TOUR_SERVICES: Reenio `service id:label` pairs, e.g. `38280:JIC,50516:KUMST,43587:EN`
* REPORT_FIRST_PROJECT_SERVICES: same for První projekty, e.g. `39407:CNC frézování`
* REPORT_REENIO_DONE_STATE: Reenio reservation state counted as checked in, default 4 "proběhla" (states in the
  Reenio manual, Integrace a aplikace > API); state 0 "nová" (nobody marked it) is listed in the notes
* REPORT_INTRO_COURSES: Fabman training course ids of the introduction (2382, 2539); the rest are machine trainings
* REPORT_FUNNEL_WEEKS: weeks of Tours the funnel follows, default 8
* REPORT_MAX_SESSION_HOURS: default 12
* REPORT_SEND_HOUR: default 8; `any` sends on every run (tests)
* REPORT_DRY_RUN: default `true` - log the subject only
* REPORT_HTML_OUT: write the email to this file instead of sending (local test)

<br>

# REMINDERS

`SCHEDULED_TASK=reminders` (**reminders.py**) sends reminder emails once a day to people who came close to FabLab but
did not become members:

* **Tour** - `REMINDERS_TOUR_DAYS` (default 3, 10, 30) days after someone's first checked-in Tour in Reenio, if they
  hold no paid package since.
* **Registration** - `REMINDERS_REGISTRATION_DAYS` (default 3, 10) days after a Fabman account was created, if it
  never held a paid package. Whoever was on a Tour lately gets the Tour series instead, never both.

Each email is an Ecomail transactional template (`/transactional/send-template`), one person at a time - no Ecomail
lists or automations; texts are edited in Ecomail. A step goes out on its day only, so the scheduler keeps no record of
what it sent. Before every email it checks Fabman again, so nobody who paid gets one. Skipped: the team and lecturers,
people without an e-mail, anyone unsubscribed, complained or hard-bounced in the newsletter list
(`REMINDERS_NEWSLETTER_LIST_ID`, default 9), and anyone who used the opt-out link.

The opt-out link (`*|OPT_OUT_URL|*` in the templates) leads to the bridge, `/reminders/opt-out`, signed with the
bridge's `SECRET_KEY`. Tour visitors often have no Fabman account, so the opt-out is kept in Postgres (table
`reminder_opt_outs`, a SHA-256 of the address, never the address itself). One opt-out stops both series. The log
carries counts only.

Railway cron service with root `stories/`, schedule `0 8,9 * * *` (UTC), start command `python run.py`. Only the run
that lands on `REMINDERS_SEND_HOUR` (default 10) in Prague sends.

* FABMAN_API_KEY, ECOMAIL_API_KEY, REENIO_API_KEY: references to the other services
* DATABASE_URL: reference to the Postgres service (the bridge needs it too)
* REMINDERS_LINK_SECRET: reference to the bridge's `SECRET_KEY`
* REMINDERS_OPT_OUT_URL: default `https://pocfablabbridge-production.up.railway.app/reminders/opt-out`
* REPORT_TOUR_SERVICES (or REMINDERS_TOUR_SERVICES), REPORT_MEMBER_PACKAGES, REPORT_INTERNAL_PACKAGES,
  REPORT_LECTOR_MEMBERS: same values as on the weekly report
* REMINDERS_TOUR_TEMPLATES / REMINDERS_REGISTRATION_TEMPLATES: Ecomail template ids, comma separated, one per step;
  a step without one is skipped, so a series can go live one email at a time
* REMINDERS_TOUR_SUBJECTS / REMINDERS_REGISTRATION_SUBJECTS: subjects separated by `|`
* REMINDERS_FROM_EMAIL / REMINDERS_FROM_NAME / REMINDERS_REPLY_TO: default `info@fablabbrno.cz`, `FabLab Brno`
* REMINDERS_SEND_HOUR: default 10; `any` runs on every run (tests)
* REMINDERS_DRY_RUN: default `true` - log who would get which email, as counts
* REMINDERS_TEST_EMAIL: one email per step goes to this address instead, with a real person's merge tags; its opt-out
  link switches off the test address

Template merge tags: `*|OPT_OUT_URL|*` (both series), `*|TOUR_PLACE|*`, `*|TOUR_DATE|*`, `*|HAS_ACCOUNT|*` ("ano" or
empty) for the Tour series, `*|FIRST_NAME|*` for both.
