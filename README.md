# ApplyMate

Find job openings of every type and field, in every country, straight from employers' own applicant-tracking
systems (Workday, Greenhouse, Lever, Ashby, SmartRecruiters, iCIMS, SuccessFactors, Taleo, Oracle,
Workable, BambooHR, Jobvite, ADP, Dayforce, UKG, Eightfold, plus JSON-LD career pages). For each
job you get the **direct apply link** and, on request, an **ATS-optimised, keyword-targeted resume
and cover letter (PDF)**. Several people can use one install, each with their own profile.

* Co-op, internship, new-grad, summer student, full-time, part-time, contract, temporary,
  seasonal and casual jobs, in tech, healthcare, trades, retail, hospitality, government,
  education, banking, engineering, automotive, logistics and more (41 fields in `fields.yaml`), from student to director.
* Seed list of 600+ employers, strongest in Canada (`companies.yaml`), with every board per company (corporate,
  early-talent, retail, clinical…). Each identifier was checked with one live request;
  unverified ones are marked `verified: false` with the reason.
* Polite fetching: respects robots.txt, 1 request/second per host, exponential backoff,
  `Retry-After`, a generic user agent. It never logs in, never solves captchas, and reads
  public endpoints only.
* Strict honesty: resumes and cover letters contain **only** facts from your
  `master_resume.yaml`. Requirements you don't meet go to a "gaps" list in `match_notes.md`,
  never into the documents.

---

## 1. Setup

Requires Python 3.10+ (3.12 recommended). WeasyPrint needs Pango (`brew install pango` on macOS,
`apt install libpango-1.0-0 libpangoft2-1.0-0` on Debian/Ubuntu). If WeasyPrint can't load, the
builder falls back to Playwright (`pip install playwright && playwright install chromium`).

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e .
cp .env.example .env          # optional: ANTHROPIC_API_KEY, SMTP/Telegram/Discord settings
pytest -q                     # all tests use saved sample responses, no network
```

`.env`, `profiles/`, `data/`, `logs/` and `users.yaml` are git-ignored, so nobody's resume,
tracker or personal data is ever committed.

## 2. Profiles (one per person)

```bash
applymate profile create "Jordan Lee" --email jordan@example.com --city Windsor
applymate profile create "Alex Morgan" --from-resume ~/Downloads/alex_resume.pdf   # auto-fill
applymate profile list
```

Each person gets `profiles/<id>/`:

| file | what it is |
|---|---|
| `profile.yaml` | preferences: job types, seniority, fields, target titles, skills, licences, student term info, locations / commute, work mode, minimum pay, languages, eligibility flags, watchlist companies, exclude keywords, notification channels |
| `master_resume.yaml` | **the only source of facts** for resumes and cover letters |
| `cover_letter_base.md` | optional: your tone and motivations (used for voice only) |
| `applications/` | generated documents (`<Company>/<JobTitle>_<jobid>/…`) |

Choose a profile with `--profile <id>` or `APPLYMATE_PROFILE=<id>`. If only one profile
exists, it's used automatically.

Your name, email and contact details come only from your profile and master resume. Nothing
is hard-coded.

### master_resume.yaml for different fields

See `examples/`: `master_resume_nursing.yaml` (healthcare layout), `master_resume_trades.yaml`
(trades layout) and `master_resume_retail.yaml` (retail/hospitality/service layout). The test
profile in `tests/conftest.py` is a student/tech example. Key rules:

* `experience[].bullets`: one real accomplishment per bullet. Include numbers only if they're
  true. They are never invented or changed.
* Dates: `2024-05`, `May 2024` or `present`. Resumes print them as `MMM YYYY`.
* `licences_certifications`: name, issuer, number, date, expiry. In healthcare layouts,
  registrations (RN, RPN, "College of…") go under *Licences & Registration* and the rest
  (BLS, WHMIS…) under *Certifications*.
* Trades: `tools_equipment`. Retail/hospitality: `availability`. Creative: `contact.portfolio`.
* `type: part-time` on a job counts as half time when ApplyMate works out your years of experience.

Section order is chosen per job:

| layout | order |
|---|---|
| student / entry | Summary, Skills, Education, Projects, Experience, Certifications |
| experienced | Summary, Experience, Skills, Education, Certifications |
| healthcare | Summary, Licences & Registration, Clinical Experience, Education, Certifications |
| trades | Summary, Tickets & Certifications, Experience, Tools & Equipment, Education |
| retail / hospitality / customer service | Summary, Experience, Skills, Availability |
| creative | as above plus a Portfolio line |

## Connected accounts

On **Connected accounts** in the dashboard, each person can add:

- **GitHub**: public projects and their READMEs, through GitHub's public API.
- **Portfolio**: projects on their own site, including ones stored in the page's scripts (read as text, never run).
  robots.txt is respected and private network addresses are refused.

Nothing is added to `master_resume.yaml` until the person ticks it. The version before the last change is kept as
`master_resume.previous.yaml`.

## 3. Fetching jobs

```bash
applymate fetch                       # every enabled source; scores every profile afterwards
applymate fetch --company "RBC"       # one company
applymate fetch --source workday      # one ATS
applymate fetch --dry-run             # fetch and classify, store nothing
applymate health                      # per-board counts; boards that need fixing
```

Fetching is shared by all profiles, but scores, filters and the tracker are per profile. Only
new or changed postings get a detail request, ETags are honoured, and a posting that
disappears is marked closed, never deleted. A board that comes back 404 or empty 3 runs in a row
is flagged **needs fixing** in the health report. Logs are JSON lines in `logs/applymate.jsonl`,
with rotation.

Aggregators (Job Bank, Adzuna, Intern List, Indeed, LinkedIn) are switched on or off in
`config.yaml → aggregators`; only Intern List is on in the supplied file.
Before using any, ApplyMate checks robots.txt and a built-in terms gate. Indeed and LinkedIn are
refused by that gate. Job Bank, if you enable it, is crawled slowly (robots crawl-delay). Its
postings are stored as non-employer sources. When a posting links to the employer's own ATS,
that link becomes the apply link, and the employer is recorded for auto-discovery. A job seen
only on an aggregator is stored as `unverified` and stays out of search, matches and the dashboard
until the employer's own site lists it too.

Intern List (intern-list.com) is read from its sitemap and job pages, about 1,500 pages at one per
second, so the first run takes about 25 minutes. Its `?k=…` category tables are Airtable embeds,
which Airtable's robots.txt disallows, so those are not read.

After a change to the location rules, `applymate recheck-locations --dry-run` lists stored jobs
whose country was read wrongly; run it without `--dry-run` to correct them.

Login-only portals (e.g. university co-op systems) are never scraped. Export what you can see
and import it instead:

```bash
applymate import my_coop_jobs.csv --profile jordan
# columns: company,title,location,url,description,job_type,deadline,posted,pay,req_id,status,notes
```

### Adding companies and fields

```bash
applymate discover https://careers.example.ca --name "Example Corp"   # finds every ATS board
applymate add-company --name "Example Corp" --ats greenhouse --token examplecorp
```

Every board is verified with one live request. Anything that can't be verified is saved with
`verified: false` and a note, and identifiers are never guessed. You can also edit
`companies.yaml` directly. To add a field, add an entry to `fields.yaml` (label, layout, title
phrases, body phrases), then run `applymate reindex`.

## 4. Matching and search

```bash
applymate list --profile jordan                  # ranked matches (score, then newest)
applymate list --flagged                         # kept but flagged (e.g. "returning to school")
applymate show 123                               # one job with the match breakdown
applymate search --keywords "data analyst" --location Toronto --job-type co-op --term "May 2027"
applymate search --no-profile --keywords nurse --location Windsor   # without a profile
applymate search --keywords BI --save "BI roles" --notify          # saved search with alerts
applymate search --keywords "summer student" --live                # fetch fresh first
```

The score (0–100) combines title, skills, field, job type, seniority, licences, location and pay
(weights are in `config.yaml`). A job whose skills you mostly lack can't score high on title
alone. Jobs are dropped for hard mismatches: outside the countries you picked, outside your locations or commute,
excluded keywords, pay below your minimum, ineligible co-op term or length, or asking 3+ years
more experience than you have. Jobs with an eligibility concern are **flagged, not hidden**:
they show the exact sentence (citizenship or clearance, French required, own vehicle,
returning-to-school, missing licence…).

In custom search, blank fields fall back to your profile and filled fields override it. With all
fields blank you get the default ranking.

## 5. Resumes and cover letters

```bash
applymate tailor 123 --profile jordan            # one job
applymate tailor --top 10                        # your top 10 matches
applymate tailor --company "RBC"                 # every match at a company
applymate tailor 123 --force --instructions "lead with the WFCU co-op"
```

Each kit is saved in `profiles/<id>/applications/<Company>/<Job title>_<job id>/`:

* `<First>_<Last>_Resume_<Company>_1pg` and `_2pg`, each as PDF and Word: one column, standard headings, no tables
  or headers and footers. The 2-page version is skipped when the record has only enough content for one page.
* `<First>_<Last>_CoverLetter_<Company>`, PDF and Word: one page, 300 to 400 words when Claude writes it.
* `<First>_<Last>_Application_<Company>.pdf`: letter and resume together, when the posting asks for one file.
* `application_form.md`: every job field and the skills line, ready to paste. The dashboard has Copy buttons for them.
* `job_description.md`: the posting, word for word.
* `match_notes.md`: keyword coverage, the PDF checks and the gaps to prepare for.

A LinkedIn link is required, because it goes in the contact line of every resume. Sign-up asks for it, and it can be
changed under **Profile & resume**.

**Your own instructions.** The box under **Profile & resume** (saved as `resume_prompt.md`) is given to Claude for
every kit. Rules that must always hold go in `profile.yaml`:

```yaml
resume_rules:
  never_include: [data entry]              # jobs or projects with this in their name
  under_experience: {TASK: Beta Labs}   # projects that belong to a job
  experience_order: [Acme, Beta Labs]
  leave_out_sections: [volunteer]
```

**Who writes it.** With `ANTHROPIC_API_KEY` in `.env`, ApplyMate uses the Claude API. Without a key, and only on a
private install (`dashboard.require_login: false`), it uses Claude Code if it is signed in on this computer, which
counts toward that person's Claude plan. Turn that off with `tailoring.claude_code: false`. Claude gets the record
without contact details, the posting and the instructions. It has no tools. The prompts are in `prompts/*.md`.

Every line is checked: numbers and tools must come from the same job or project, and nothing may be claimed that is
not in the record. Failed lines get one round of corrections and are then left out. The finished PDFs are audited
again, and the build stops rather than ship an unsupported claim. Without Claude (or with `--no-llm`), the person's
own bullets are used, ranked for the job but not rewritten, and the letter comes from a shorter template.

## 6. Dashboard

```bash
applymate serve          # http://127.0.0.1:8000
```

* **Jobs**: filters, sortable columns, a flagged tab, and per job: Generate, Download Resume
  PDF, Download Cover Letter PDF, Download both (.zip), View match notes. Download buttons read
  "Not generated yet" until the files exist, and Generate shows a loading state.
* **Posting dates**: the original date written in the posting is used when the career site sends out a newer one.
  Jobs with no date say *Posting date unknown* and are left out of *Past 24 hours*, unless they appeared on a site
  that was read less than a day earlier.
* **Reposts**: a job is labelled *Reposted* when the employer moves its posting date, or replaces the
  listing, after ApplyMate first saw it; **Hide reposts** filters them out. Reposts from before
  the first fetch can't be known.
* **Job detail**: the description on the left; on the right the match breakdown, ATS coverage,
  inline PDF previews, and Regenerate with an extra-instructions box.
* **Find Jobs**: the custom search form, "Search live now", "Search without a profile" and
  saved searches.
* **Company**: all open postings at one employer, grouped by job type, with board
  health.
* **Tracker**: status dropdowns (new → saved → applied → assessment → interview → offer /
  rejected / withdrawn), "closing this week", stats and CSV export.
* **Profile switcher**, **Create profile** (manual, or *Upload resume to auto-fill*), and an
  editor for `profile.yaml`, `master_resume.yaml` and `cover_letter_base.md`.

A daily static snapshot per profile is written to `data/snapshots/<id>/latest.html`
(`applymate snapshot`).

**Hosting beyond localhost.** The dashboard refuses to bind to anything but localhost unless
logins are on:

```bash
# config.yaml: dashboard.require_login: true
export APPLYMATE_SECRET_KEY="$(python -c 'import secrets;print(secrets.token_urlsafe(32))')"
applymate user add jordan --profile jordan       # prompts for a password (PBKDF2-hashed)
applymate user add alex --profile alex
applymate serve --host 0.0.0.0
```

Each login sees only its own profiles: another person's jobs, tracker, documents and profile
return "not found". Forms are CSRF-protected, and documents are served only from inside the
owning profile's folder. Put it behind HTTPS (a reverse proxy) if it's reachable from the
internet.

## 7. Notifications (per person)

In each `profile.yaml`:

```yaml
notifications:
  channels: [email, telegram, discord]
  email: jordan@example.com
  telegram_chat_id: "123456789"
  instant_alerts: true
  weekly_digest: true
```

Secrets live only in environment variables (`.env`): `APPLYMATE_SMTP_HOST/PORT/USER/PASSWORD/FROM`,
`APPLYMATE_TELEGRAM_BOT_TOKEN`, `APPLYMATE_DISCORD_WEBHOOK_URL`. Override any of them per person
with `APPLYMATE_<PROFILE_ID>_<NAME>`, e.g. `APPLYMATE_JORDAN_DISCORD_WEBHOOK_URL`.

Each person gets only their own:

* **new matches since the last run**, one line per job:
  `Score - Company - Title - City - Type - Pay - Deadline - Apply link`. The first run sends one
  setup message instead of a flood.
* **instant alerts** for watchlist companies or a score ≥ 80
* **saved-search alerts**
* **"board opened"** when a board that had no matches for you now has some (e.g. a
  summer-student portal)
* **deadline reminders** 3 days and 1 day before (`notifications.deadline_reminder_days`)
* **weekly digest**

A job is recorded as notified only after a channel accepts the message, so failed sends are
retried on the next run.

```bash
applymate notify --dry-run          # print what would be sent
applymate notify --digest           # send the digest now
```

## 8. Running every 6 hours

**Continuous scanning.** `applymate serve` also scans for new postings for as long as it runs
(`applymate watch` does the same without the dashboard). Each job system has its own loop: every
10 minutes for the quick ones, 30 for the rest, or back to back when one pass takes longer. The limit
of one request per second per host still applies. The job list shows a bar when new jobs arrive.
Intervals are in `config.yaml → fetch → watch`; `applymate serve --no-scan` turns it off.

**Option A: one machine (simplest).** Fetching, scoring, notifications and snapshots all run
locally.

```bash
applymate schedule --every-hours 6           # foreground loop
# or cron:
0 */6 * * * cd /path/to/ApplyMate && .venv/bin/applymate fetch && .venv/bin/applymate snapshot
```

**Option B: GitHub Actions fetches, each person's machine scores and notifies.**
`.github/workflows/fetch.yml` runs every 6 hours. It fetches public postings, writes the health
report to the job summary, persists the DB with `actions/cache`, and publishes a **jobs-only**
bundle (`applymate export-jobs`: postings, descriptions and board health, never any profile
table) to the `applymate-data` branch. Profiles, resumes and documents never touch Actions;
`profiles/` isn't even in the repo. Each person then runs locally:

```bash
# cron, every 6 hours, on your own machine
applymate import-jobs https://raw.githubusercontent.com/<you>/<repo>/applymate-data/jobs.tar.gz --notify
```

For a private repo, set `APPLYMATE_GITHUB_TOKEN` (read-only) in your local `.env`. Any secrets
the workflow needs belong in the repository's *Settings → Secrets*. The fetch workflow needs
none.

## 9. Useful maintenance commands

```bash
applymate score --profile jordan --force    # rescore after editing profile files by hand
applymate reindex                           # after changing fields.yaml or keyword rules
applymate export --profile jordan --out jobs.csv
applymate mark 123 applied --note "via referral"
```

## Tests

`pytest -q` covers:

* every adapter, using saved real responses (Greenhouse, Lever, Ashby, Workday) or the
  documented response shape (others)
* classification: job type, seniority, field, term, licence, grad eligibility, pay, location, flags
* dedup and lifecycle
* keyword extraction and scoring
* the honesty rule (including filtering Claude's output)
* profile isolation, in the file system and through dashboard logins
* PDF parse checks for every layout
* notifications and the jobs-only sync bundle

## Auto apply

**Application answers** (in the menu) asks the questions employers ask, once. **Profile & resume → Your jobs** holds your job titles,
places and dates; a form whose autofill disagrees with them is corrected. **Apply → Auto apply** on a job then builds
the resume for that job, fills in the employer's form, and stops for your check. It is sent only when you press **Submit**, within 5 minutes.
The employer's page and a chat sit side by side in ApplyMate. When it's your turn, click and type on the page right there;
what you type goes only to that page and is never saved or logged. **Open in Chrome** shows the real window, for a CAPTCHA,
a pop-up or choosing a file (`auto_apply.screen: two_windows` always uses it). The chat says what is happening, asks what it doesn't know, and takes
**stop**, **continue**, **submit** and **end**.

* Install: `pip install -e '.[autoapply]'`. Needs Google Chrome. Runs only on your own computer, never with `require_login`.
* Greenhouse, Ashby, Lever and Workable forms are filled in and sent completely. Sites that need an account (Workday,
  SuccessFactors, ...) wait for you to sign in or create the account in the window, then ApplyMate fills in the form.
  You stay signed in for the next job there. It never asks for or stores a password. You may have to finish some forms.
* A required question your profile doesn't answer stops the application before it is sent and is added to your answers page.
* Claude may answer unusual questions, only from your saved answers and resume. Diversity answers are never sent to it.
* CAPTCHAs are never bypassed. A job is never sent twice, and there is a daily limit (`auto_apply` in `config.yaml`).

## Countries

ApplyMate reads jobs from every country. To keep only some, list them under `fetch.countries` in `config.yaml`. Each person picks
the countries they can work in on their Profile page. The Jobs page opens with the country their computer is in (by its time zone;
no outside service is asked) until they choose another one on the Profile page. Work-permit answers are only used for the country they are true for.
On very large job sites, only the newest postings outside Canada are read.

Place names come from [GeoNames](https://www.geonames.org/), licensed under CC BY 4.0. The resume font is Carlito (SIL Open Font License).
