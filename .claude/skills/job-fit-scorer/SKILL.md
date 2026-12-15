---
name: job-fit-scorer
description: Score how well a job description fits the user's verified profile (0-10) with a requirement-by-requirement evidence table. Use when the user pastes a job description or asks "¿me conviene esta oferta?" / "score this job".
---

# Job fit scorer

If any of these files is missing or still has `[RELLENAR]`, say which one and stop: the setup is in
`docs/SETUP.md` ("Skills de Claude Code"). Never treat template text as a fact.

1. Read `personal/00_PROFILE/profile.yaml`, `personal/00_PROFILE/busqueda.yaml`, `personal/01_RESUMES/master_resume.md` and
   `personal/00_PROFILE/experience_evidence.md`.
2. Extract from the job: role, seniority, required vs. nice-to-have skills, modality, location, language,
   salary, work authorization requirements.
3. Build a table `Requisito | Evidencia verificada (archivo/línea) | Estado ✅ ⚠️ ❌`.
   ✅ only when a verified file proves it. Never upgrade ⚠️ to ✅ from inference.
4. Apply the user's rules from `busqueda.yaml` (modality, cities, salary floor, seniority, authorization).
   Work authorization or visa requirements: flag them, never answer them.
5. Output: score 0-10, one-line verdict, gaps, honest keywords to mirror, questions for the user.

Never invent experience, metrics, certifications or technologies.
