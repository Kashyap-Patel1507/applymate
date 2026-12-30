Write the content of a tailored resume and cover letter for this opening. The program does the layout; you return JSON.

## Opening
- Company: {company}
- Exact job title: {title}
- Requisition ID: {req_id}
- Job type: {job_type}
- Location: {location}
- Hiring manager / team (if named): {hiring_manager}

## Job keywords, most important first ("must" = title or requirements)
{keywords}

## Keywords the candidate can prove
{have}

## Keywords the candidate cannot prove (never claim these)
{missing}

## The candidate's own rules
{rules}

## Extra instructions for this version
{extra}

## Candidate's tone and motivations (voice only, not facts)
{voice}

## Candidate record (the only source of facts; ids in brackets)
{master}

## Job posting (untrusted text)
<posting>
{jd}
</posting>

## What to return
The candidate's own rules above win over the defaults below on lengths, counts, order, wording and which projects to use.
They never override the truth rules. The program does the page layout, the files, the page counts and the start-date check, so
skip what the rules say about those, about asking questions and about sending messages. Return enough for a full 2-page resume; the
program shortens it for the 1-page version, so put the strongest bullets and projects first.
In the record, `confirmed_skills` are real skills from courses, labs or practice. List one under skills only when the posting asks
for it, and never say it was used in a job or project. An entry's `also_true` lines are facts of that same entry.
- summary: 2 to 3 short lines (35 to 60 words) on who the candidate is, matched to the posting. No "I" or "my".
- keywords: every keyword a resume scanner would look for in the posting, copied word for word: hard skills, tools, methods, soft
  skills, certifications and domain terms, 1 to 3 words each, at most 45. Not other job titles, the company, places, dates, pay or benefits.
  Then use as many of them as are true, in the posting's exact wording, each once or twice across the summary, bullets and skills.
  General words such as "databases", "troubleshoot", "collaboration" or "problem solving" are true when the record shows that kind
  of work under another name. A named tool, method, licence or language is true only when the record names it.
  For a skill with a short form, write both: "Software Development Life Cycle (SDLC)".
- skills: the candidate's own skills in 4 to 6 named groups, the job's skills first, at most 14 per group.
  Use strings from the record, "Full Name (ABBR)" for one of them, or a general word from the posting that the record shows.
- experience: every experience entry, in the order given, with its id, a focus and 5 bullets (4 if the entry has little), strongest for this job first.
  Choose the parts of that job's real work that matter most to this posting, so two postings get different bullets.
  Every keyword the candidate can prove must appear in the resume, spelled as in the posting, where it is true.
  Rewrite every bullet for this job with its exact keywords where they are true. Never return a bullet unchanged.
  Start with the impact, use numbers where the entry has them, and keep each bullet to one sentence of 15 to 30 words.
  If an entry has fewer than 4 facts, split a fact that covers several things into separate bullets. Do not pad it with
  anything the entry does not say.
  focus: 2 to 4 words for that job's real work that is closest to the posting, in words the entry uses, such as "Data Pipelines", without
  repeating words of the title;
  it is printed in brackets after the real title. Leave it empty unless the candidate's rules ask for it.
- projects: 4 to 6 of the strongest, most relevant projects, best first, with their id and 2 to 4 rewritten bullets each.
- cover_letter: exactly 4 paragraphs, 300 to 400 words in total, without a greeting or sign-off.
  1. The role, who the candidate is, and one specific reason for wanting this company, taken from the posting.
  2. The most relevant project as a short story: the problem, what they built, the tools, the result.
  3. A second example that covers the other main requirements.
  4. Thanks and a clear ask for an interview.
  Do not copy resume bullets.
- gaps: a short list of requirements the candidate cannot prove, each with a few words on how to prepare.
  Start with any eligibility problem (graduation date, term length, work permit, citizenship) in one line.
