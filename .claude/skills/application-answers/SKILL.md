---
name: application-answers
description: Draft answers for job application form questions and recruiter messages from verified facts, leaving sensitive questions to the user. Use when filling application questions, "why do you want to work here", or drafting a recruiter message.
---

# Application answers

If any of these files is missing or still has `[RELLENAR]`, say which one and stop: the setup is in
`docs/SETUP.md` ("Skills de Claude Code"). Never treat template text as a fact.

1. Answer only from verified files (`personal/00_PROFILE/`, `personal/01_RESUMES/master_resume.md`) and the job description.
2. Sensitive questions — visa, work authorization, salary expectations, relocation, demographic, disability,
   background check, legal declarations — are NEVER answered. Write `[PREGUNTAR AL USUARIO: <pregunta>]`.
3. Keep answers short (≤ 120 words unless the form asks for more), specific to the company, no clichés.
4. Recruiter messages: ≤ 90 words, mention one verified achievement relevant to the role and one concrete ask.
5. Save drafts in `personal/03_APPLICATIONS/<YYYY-MM-DD>_<company>_<role>/` (`05_respuestas_formulario.md` / `04_mensaje_reclutador.md`).
6. Never submit, send or click Apply/Continue. The user reviews and sends.
