Dice Easy Apply automation uses Playwright with a persistent browser profile. It logs into Dice once, reuses that saved session on later runs, and drives the real Easy Apply UI instead of trying to replay cookies or private API requests.

This configuration is currently tuned for `1099` and `C2C` Java contract roles. It rejects `W2-only` postings.

Files

- Script: apply_dice.py
- Resume matcher: resume_matching.py
- Resume tailoring: resume_tailoring.py
- Resume text extraction: resume_text_extraction.py
- Resume directory: Resumes-Flavoured
- Tailored resume directory: Tailored-Resumes
- Saved Dice session: .dice-playwright-profile
- Applied-job log: dice_applied_jobs.json

What the script does

- Opens Dice job search results filtered to Easy Apply jobs.
- Opens each Dice Easy Apply flow in the browser.
- Phase 1 selects the best resume from Resumes-Flavoured based on the job title, job description text, extracted resume text, intent dimensions, semantic similarity, and job-keyword coverage.
- Phase 2 creates a tailored docx copy for the selected resume by adding 2 to 3 new resume bullets under the top 3 recent experience sections to cover missing job keywords and technologies.
- If Dice already has a default resume selected, it can use the resume actions menu and choose Replace before selecting the new file.
- Clicks Next, Continue, or Review as needed.
- Clicks Submit only when not running in dry-run mode.
- Skips jobs that are already recorded locally or already marked as Applied on Dice.
- Skips jobs that redirect to an external employer site.

Dry-run behavior

- Dry-run does not click Submit.
- Dry-run does not upload a resume file.
- Dry-run does not replace the existing uploaded resume in Dice.
- Dry-run can still open the Easy Apply flow and click intermediate buttons like Next, Continue, or Review so the flow can be tested safely.

Stop-before-submit behavior

- Stop-before-submit does upload or replace the resume.
- Stop-before-submit advances through the Easy Apply flow until the final Submit step.
- Stop-before-submit does not click Submit.
- Stop-before-submit does not record the job as applied.

Prerequisites

1. Python 3.11 or compatible Python installed.
2. Dependencies installed from the repo root.
3. A Dice account you can log into manually the first time.
4. Resume files placed in Resumes-Flavoured.
5. Optional: set `OPENAI_API_KEY` to enable GPT-generated tailoring bullets. Without it, the script uses a local fallback generator.

Install dependencies

From the repo root:

```powershell
python -m pip install -r .\requirements.txt
```

If you are using the configured conda environment:

```powershell
C:/Users/mutya/miniconda3/Scripts/conda.exe run -p C:\Users\mutya\miniconda3 --no-capture-output python -m pip install -r .\requirements.txt
```

How to run

From the repo root:

```powershell
python .\automated_job_application_dice\apply_dice.py --dry-run --max-pages 1 --max-jobs-per-page 3
```

From inside automated_job_application_dice:

```powershell
python .\apply_dice.py --dry-run --max-pages 1 --max-jobs-per-page 3
```

First-time login bootstrap only

Use this when you only want to establish the saved Dice session and exit:

From the repo root:

```powershell
python .\automated_job_application_dice\apply_dice.py --bootstrap-login-only --login-timeout 1200
```

From inside automated_job_application_dice:

```powershell
python .\apply_dice.py --bootstrap-login-only --login-timeout 1200
```

After the browser opens, complete the Dice login manually. The session is saved into .dice-playwright-profile for future runs.

Safe test runs

One job only:

```powershell
python .\automated_job_application_dice\apply_dice.py --dry-run --max-pages 1 --max-jobs-per-page 1
```

Small batch:

```powershell
python .\automated_job_application_dice\apply_dice.py --dry-run --max-pages 2 --max-jobs-per-page 5
```

Resume change test without submitting

```powershell
python .\automated_job_application_dice\apply_dice.py --stop-before-submit --max-pages 1 --max-jobs-per-page 1
```

Real runs

One job:

```powershell
python .\automated_job_application_dice\apply_dice.py --max-pages 1 --max-jobs-per-page 1
```

Multiple jobs:

```powershell
python .\automated_job_application_dice\apply_dice.py --max-pages 3 --max-jobs-per-page 10
```

CLI options

- --dry-run
  Opens the flow and tests it without submitting or changing the uploaded resume file.
- --stop-before-submit
  Uploads or replaces the resume, advances to the final Submit step, and stops without submitting.
- --max-pages N
  Limits how many results pages are scanned.
- --max-jobs-per-page N
  Limits how many Easy Apply jobs are processed on each page.
- --profile-dir PATH
  Uses a custom persistent Playwright profile directory.
- --resume-dir PATH
  Uses a custom folder containing resume files.
- --tailored-resume-dir PATH
  Uses a custom folder for generated tailored docx copies.
- --enable-resume-tailoring
  Turns on phase 2 and uploads a generated tailored docx when applicable. By default, the script uploads the selected base resume directly.
- --login-timeout SECONDS
  Gives more time to complete the initial manual Dice login.
- --url URL
  Overrides the Dice search URL.
- --bootstrap-login-only
  Opens Dice, waits for login, saves the session, and exits without scanning jobs.

Resume selection behavior

- Resume files are read from Resumes-Flavoured by default.
- Supported file types: .pdf, .doc, .docx
- The script extracts text from resume files and combines that with the filename during matching.
- It builds weighted intent signals for backend, frontend, full stack, React, Angular, cloud, AWS, Azure, and GCP.
- It combines those intent signals with semantic text similarity, explicit job-keyword coverage, and filename-level variant matches so a better overall resume can win even when simple keyword counts would be misleading.
- If the currently selected resume already matches the chosen resume, the script keeps it.
- If Dice shows an existing default resume, the script attempts to open the resume actions menu and choose Replace before selecting the new file.

Resume tailoring behavior

- Phase 2 only generates a tailored copy for docx resumes.
- It inspects the top 3 most recent experience blocks under Work Portfolio, which in the backend resume are Barclays, Cardinal Health, and Truist.
- It finds job keywords that are missing from those recent experience sections.
- It adds 2 to 3 new bullet points per section instead of appending a single generic sentence.
- If `OPENAI_API_KEY` is set, it uses the OpenAI API to generate those bullets; otherwise it falls back to a deterministic local generator.
- It preserves the original bullets and inserts the new tailored bullets at the end of each targeted experience section.
- Tailored copies are written to Tailored-Resumes and the generated file is the one uploaded to Dice.

Output and logs

- The script prints which job is being processed.
- It prints which resume was selected for each job.
- On successful apply runs, the job is recorded in dice_applied_jobs.json.
- On dry-runs, the log still records the job locally with dry_run: true after the flow succeeds.

Resume pipeline tests

```powershell
python -m unittest automated_job_application_dice.test_resume_pipeline
```

Recommended workflow

1. Run --bootstrap-login-only once if the Dice session is not established yet.
2. Run --dry-run with one job.
3. Check the terminal output to confirm the chosen resume is correct.
4. Increase --max-jobs-per-page only after the one-job dry-run looks correct.
5. Use the default base-resume upload flow first. Only add `--enable-resume-tailoring` when you specifically want to test or use resume rewriting.
6. Remove --dry-run only when you are ready for real submissions.

Limitations

- Dice may still require login again, show captcha, or change selectors.
- Some jobs open external employer sites instead of Dice Easy Apply and are skipped.
- If Dice changes the resume UI, the replace selectors may need to be adjusted.
