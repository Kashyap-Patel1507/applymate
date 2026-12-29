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
- skills: the candidate's own skills in 4 to 6 named groups, the job's skills first. Use exact strings from the record.
- experience: every experience entry, in the order given, with its id and 5 bullets (4 if the entry has little), strongest for this job first.
  Choose the parts of that job's real work that matter most to this posting, so two postings get different bullets.
  Every keyword the candidate can prove must appear in the resume, spelled as in the posting, where it is true.
  Rewrite every bullet for this job with its exact keywords where they are true. Never return a bullet unchanged.
  Start with the impact, use numbers where the entry has them, and keep each bullet to one sentence of 15 to 30 words.
  If an entry has fewer than 4 facts, split a fact that covers several things into separate bullets. Do not pad it with
  anything the entry does not say.
- projects: 4 to 6 of the strongest, most relevant projects, best first, with their id and 2 to 4 rewritten bullets each.
- cover_letter: exactly 4 paragraphs, 300 to 400 words in total, without a greeting or sign-off.
  1. The role, who the candidate is, and one specific reason for wanting this company, taken from the posting.
  2. The most relevant project as a short story: the problem, what they built, the tools, the result.
  3. A second example that covers the other main requirements.
  4. Thanks and a clear ask for an interview.
  Do not copy resume bullets.
- gaps: a short list of requirements the candidate cannot prove, each with a few words on how to prepare.
