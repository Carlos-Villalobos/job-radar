---
name: job-fit-scorer
description: Score how well a job description fits the user's verified profile (0-10) with a requirement-by-requirement evidence table. Use when the user pastes a job description or asks "is this job a good fit?" / "score this job".
---

# Job fit scorer

If any of these files is missing or still has `[FILL IN]`, say which one and stop: the setup is in
`README.md` ("Claude Code skills"). Never treat template text as a fact.

1. Read `personal/00_PROFILE/profile.yaml`, `personal/00_PROFILE/job_search.yaml` (older copies: `busqueda.yaml`), `personal/01_RESUMES/master_resume.md` and
   `personal/00_PROFILE/experience_evidence.md`.
2. Extract from the job: role, seniority, required vs. nice-to-have skills, modality, location, language,
   salary, work authorization requirements.
3. Build a table `Requirement | Verified evidence (file/line) | Status ✅ ⚠️ ❌`.
   ✅ only when a verified file proves it. Never upgrade ⚠️ to ✅ from inference.
4. Apply the user's rules from `job_search.yaml` (modality, cities, salary floor, seniority, authorization).
   Work authorization or visa requirements: flag them, never answer them.
5. Output: score 0-10, one-line verdict, gaps, honest keywords to mirror, questions for the user.

Never invent experience, metrics, certifications or technologies.
