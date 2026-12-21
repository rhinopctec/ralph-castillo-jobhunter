# Ralph Castillo JobHunter

A private, self-hosted job search tracker. It finds matching jobs on job sites and company career pages, prepares a resume and cover letter for each one, and tracks every application through to an offer.

## Install

On a Linux server with Docker and git, as root:

```bash
curl -fsSL https://raw.githubusercontent.com/rhinopctec/ralph-castillo-jobhunter/main/install.sh | bash
```

This installs to `~/docker/jobhunter`, creates `.env` with new secrets, starts the app, and prints the address and your setup code. Run it again to update: it backs up the database to `backups/` first and keeps your `.env`. It works only while this repository is public.

To use another port, or a name instead of the server's IP address, end the command with `| JOBHUNTER_PORT=9443 JOBHUNTER_HOST=jobs.example.lan bash`.

After you create your account, turn on two-step sign-in in **Settings**.

### Manual install

1. Copy this folder to the server and open a terminal in it.
2. Create the settings file, using the name or IP address you will type in the browser:

   ```bash
   sh setup.sh 192.168.1.50
   ```

3. Start the app:

   ```bash
   docker compose up -d --build
   ```

4. Open `https://192.168.1.50:8443` and create your account with the setup code that step 2 printed.
5. In **Settings**, turn on two-step sign-in.

The app makes its own HTTPS certificate, so the browser shows a warning on the first visit. To remove it, copy the certificate off the server and add it to your PC's trusted root certificates:

```bash
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt jobhunter-root.crt
```

Keep the app on your home or office network, or reach it over a VPN.

## Turn on the optional parts

Edit `.env`, then run `docker compose up -d` again.

| To get | Set |
|---|---|
| Federal government jobs | `USAJOBS_EMAIL` and `USAJOBS_API_KEY`, free from [developer.usajobs.gov](https://developer.usajobs.gov) |
| Ads gathered from many boards | `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`, free from [developer.adzuna.com](https://developer.adzuna.com) |
| Other companies' career pages | `GREENHOUSE_BOARDS`, `LEVER_SITES` or `ASHBY_BOARDS`, using the name in the company's job link |
| Custom cover letters, written automatically for up to 10 strong matches a day, and AI tailoring | `ANTHROPIC_API_KEY`, from [platform.claude.com](https://platform.claude.com). Usage is billed to that account |
| Email alerts, a daily summary and applying by email | the `SMTP_` lines, `MAIL_FROM` and `NOTIFY_EMAIL` |

## Where jobs come from

The **Sources** page shows every site, when it was last checked, and any problem.

- **Scanned without setup:** Dice, Himalayas, Jobicy, Remotive, Remote OK, We Work Remotely, and a starter list of security companies' career pages.
- **Scanned once you add a free key:** USAJOBS and Adzuna.
- **Ready-made searches that you open yourself:** Indeed, LinkedIn, ZipRecruiter, Glassdoor, Monster and CareerBuilder. They do not let other programs read their listings. Add the good ones with **Add a job by hand**.

Jobs at a company you still work for, meaning a role dated "Present" in your fact library, are left out.

## How matching works

Each job is scored against both resume versions, and the better fit wins. Only fully remote jobs open to people in the U.S. are kept. Hybrid and on-site jobs, and ads that do not clearly say they are remote, are left out. To include jobs near home as well, set `PROFILE_REMOTE_ONLY=false`. Support jobs rank higher when they offer overnight, weekend or rotating shifts, temporary or contract work, or a quick start. They rank much lower when the hourly pay is under `SUPPORT_MIN_HOURLY`. That is a floor, so better pay never counts against a job.

## From job to application

1. Open a job under **Letters written for you** on the dashboard. For any other job, choose **Prepare application**, then **Tailor with AI**, or edit the standard version yourself.
2. Read the letter and change anything that does not sound like you.
3. Choose **Save and approve**. Figures and certifications that are not in your fact library are flagged first. Any later change needs a new approval.
4. Send it on the employer's page, by email to an address the employer published, or with a key the employer gave you.
5. Record what happens next, so that **Analytics** can show which resume gets interviews.

The app does not log in to or scrape sites that forbid it, such as Indeed and LinkedIn, and never submits anything by itself. Greenhouse and Lever accept outside submissions only with a secret key created by the employer, and most employers do not give one to applicants.

## Your facts and resumes

`candidate/facts.json` is the single source for both resumes and every AI draft. The AI chooses which bullets to show and writes the summary and letter. It cannot change bullets, job titles, dates or certifications. You can edit the library in the app under **Resumes**. That copy is stored in the database and is used instead of the file.

To rebuild the files in `candidate/` after editing `facts.json`, run `python scripts/build_resumes.py`, then `scripts/export_pdfs.ps1` on a PC with Word.

## Look after it

- **Back up:** `docker compose exec -T db pg_dump -U jobhunter jobhunter > jobhunter-backup.sql`. Also keep a copy of `.env`: without `APP_SECRET`, saved employer keys and two-step sign-in cannot be read.
- **Update:** run the quick install command again. For a manual install, back up, copy the new files over, then run `docker compose up -d --build`.
- **Forgot your password:** `docker compose exec web python -m app.admin reset-password`
- **Lost your authenticator:** `docker compose exec web python -m app.admin disable-mfa`
- **See problems:** `docker compose logs --tail 100 web worker`

## Tests

GitHub Actions runs the tests on every push. It also installs the app the way this page describes, uses it through a real browser, and checks the dependencies for known vulnerabilities.
