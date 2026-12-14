Tailor the candidate's resume and write a cover letter for this opening.

## Opening
- Company: {company}
- Exact job title: {title}
- Job type: {job_type}{term}
- Location: {location}
- Hiring manager / team (if named): {hiring_manager}
- Resume layout: {layout}; page limit: {page_limit}

## Weighted job keywords (most important first; "must" = title/requirements)
{keywords}

## Keywords the candidate genuinely has (from the master resume)
{have}

## Keywords the candidate does NOT have (never claim these)
{missing}

## Job description
{jd}

## Candidate master resume (the ONLY source of facts; bullet ids in brackets)
{master}

## Candidate's voice / motivations (tone only, not facts)
{voice}

## Extra instructions from the candidate for this generation
{extra}

## What to return (JSON matching the schema)
- headline: a short line under the name that matches the job title as closely as the candidate's
  real background honestly allows (e.g. "Data Analyst | SQL · Power BI").
- summary: 2–3 lines using the top 5–6 keywords the candidate has. First use of an acronym
  should be written in both forms where helpful, e.g. "Amazon Web Services (AWS)".
- skills_order: the candidate's own skills, most relevant first (exact strings from the master resume).
- bullets: for each chosen bullet id, optional rewritten text (action verb + what was done +
  job keyword + measurable result ONLY if the number exists in that bullet). Order by relevance.
  Choose enough bullets to fill {page_limit} without overflowing.
- projects: ids of projects to include, most relevant first.
- cover_letter: 3–5 paragraphs, max ~350 words total, addressed to the company (and the hiring
  manager/team if named), mentioning the exact job title and job type{term_hint}, 2–3 concrete
  real examples tied to the job's requirements, and why this company (only from facts in the job
  description). Use the top 3–4 keywords naturally.
- gaps: requirements from the posting the candidate does not meet.
