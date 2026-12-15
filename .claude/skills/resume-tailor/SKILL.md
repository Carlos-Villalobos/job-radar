---
name: resume-tailor
description: Tailor the master resume to a specific job honestly — reorder and rephrase verified facts only, mark gaps. Use when the user asks to adapt/tailor their CV or resume for an opening.
---

# Resume tailor

If any of these files is missing or still has `[RELLENAR]`, say which one and stop: the setup is in
`docs/SETUP.md` ("Skills de Claude Code"). Never treat template text as a fact.

1. Source of truth: `personal/01_RESUMES/master_resume.md` + `personal/00_PROFILE/experience_evidence.md` + `personal/00_PROFILE/profile.yaml`.
   Never edit these files; write output to `personal/03_APPLICATIONS/<YYYY-MM-DD>_<company>_<role>/02_cv_adaptado.md`.
2. Allowed: select, reorder, merge and rephrase verified bullets; mirror the job's wording when the fact is true;
   move relevant skills first; cut irrelevant content.
3. Forbidden: new employers, dates, titles, metrics, tools, certifications or degrees. Every number in the output
   must appear in a verified file.
4. If the job requires something not proven, do not add it — list it at the end under `## Brechas (no incluidas)`.
5. Mark any rephrasing that goes beyond the literal source with `[INFERIDO]` so the user can approve it.
6. Finish with a checklist of every number used and the file it came from.
