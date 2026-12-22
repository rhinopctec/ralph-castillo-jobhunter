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
| The morning list by email, and applying by email | the `SMTP_` lines, `MAIL_FROM` and `NOTIFY_EMAIL` |

## Where jobs come from

The **Sources** page shows every site, when it was last checked, and any problem.

- **Scanned without setup:** Dice, Himalayas, Jobicy, Remotive, Remote OK, We Work Remotely, and a starter list of security companies' career pages.
- **Scanned once you add a free key:** USAJOBS and Adzuna.
- **Read from their alert emails:** Indeed, LinkedIn and ZipRecruiter. See the next section.
- **Ready-made searches that you open yourself:** the same three, Glassdoor, Monster and CareerBuilder. They do not let other programs read their listings. Add the good ones with **Add a job by hand**.

Jobs at a company you still work for, meaning a role dated "Present" in your fact library, are left out.

## Indeed, LinkedIn and ZipRecruiter alerts

These sites forbid automatic sign-in, but they will email you new jobs, and the app can read those emails.

1. Create a new, free mailbox used only for job alerts. Gmail works. Outlook.com does not, because it no longer accepts passwords from other programs.
2. In that mailbox, turn on two-step verification and create an app password.
3. On each site, save a search for remote jobs and have its alerts sent to the new address.
4. In the app, open **Settings**, then **Job alert mailbox**, and enter the address and app password. The password is stored encrypted.

The app reads the mailbox at every scan. It opens only mail from those three sites, never changes or deletes anything, and never visits the sites. An alert shows only part of each ad, so open the full one before you apply. To give scoring and AI tailoring the details, paste the full ad on the job's page. If a site changes its email layout, **Sources** says that no jobs could be read.

## The morning list

Each morning at `DIGEST_HOUR` you get one email with up to 12 new jobs, one per employer. Each has the pay, fit, gaps, resume version, cover letter and apply link. Below them are applications that need a follow-up. It needs the `SMTP_` settings. The gaps come from the AI if it has tailored that job. Otherwise they come from a simple check for certifications and degrees that the ad names and your resume does not. To also get an email as soon as strong matches appear, set `INSTANT_ALERTS=true`.

## Answers for application forms

**Answers** keeps what forms ask again and again, such as work authorization, pay and start date, with your work history below. Click an answer to select all of it, then copy it. Your answers are stored in your own database, not in this repository.

## How matching works

Each job is scored against both resume versions, and the better fit wins. Only fully remote jobs open to people in the U.S. are kept. Hybrid and on-site jobs, and ads that do not clearly say they are remote, are left out. To include jobs near home as well, set `PROFILE_REMOTE_ONLY=false`. Support jobs rank higher when they offer overnight, weekend or rotating shifts, temporary or contract work, or a quick start. They rank much lower when the hourly pay is under `SUPPORT_MIN_HOURLY`. That is a floor, so better pay never counts against a job.

## Tailor an application to a job you found

1. Open the job on Indeed, or any other site, so that its full description shows.
2. Press Ctrl+A, then Ctrl+C, and paste it into the box at the top of the dashboard. Add the link if you like.
3. AI finds the ad on the page, ignoring menus and other jobs, then writes a resume summary and cover letter for that job and employer. It also picks, orders and rewords your bullets.
4. Compare each reworded bullet with your original, untick any you do not like, and choose **Save and approve**.
5. Download both files, apply on the site yourself, and click **I applied**.

If the page says the job is on-site or hybrid, or does not say that it is remote, the app stops before writing anything and tells you. You can go on anyway or skip the job. `PROFILE_REMOTE_ONLY=false` turns this off.

### The browser extension: do it from the job page

For Chrome and Edge on a computer. On an open job, one click on the JobHunter icon opens a panel beside it. The panel shows whether the job is remote, how you match, any gaps, and a resume and cover letter written for that job, ready to download as PDF. After you apply on the site, click **I applied**.

1. On the dashboard, choose **add the browser extension**, then **Download the extension**. Extract the file to a folder you will keep.
2. Open `chrome://extensions` or `edge://extensions`, turn on **Developer mode**, choose **Load unpacked** and pick the `jobhunter-extension` folder.
3. Pin **JobHunter** in the toolbar. Then open a job and click it, or press Alt+J.

If the panel cannot reach JobHunter, open the app once in that browser and continue past the certificate warning. After an update of the app, download the extension again to get its newest version.

Your copy holds a private key to your server, so do not share it. The key can only send job pages, read the applications made from them, and mark them as applied or skipped. The extension reads a page only when you click it, may contact only your server, and never submits anything. You stay signed in to the job site in your own browser, and the app never sees that sign-in. LinkedIn's rules are strict about extensions, so using one there carries some risk to your account.

On a browser without extensions, the **one-click button** on the dashboard is a bookmark that opens JobHunter with the page filled in.

This needs `ANTHROPIC_API_KEY`. The page and your work history go to Anthropic, but not your phone, email or links. A paste uses two AI requests and counts once toward `AI_DAILY_LIMIT`.

## From job to application

1. Open a job under **Applications written for you** on the dashboard. For any other job, choose **Prepare application**, then **Tailor with AI**, or edit the standard version yourself.
2. Read the letter and change anything that does not sound like you.
3. Choose **Save and approve**. Figures and certifications that are not in your fact library are flagged first. Any later change needs a new approval.
4. Send it on the employer's page, by email to an address the employer published, or with a key the employer gave you.
5. If you applied on your own, click **I applied** on the job or in a list. The same opening from other sites is then taken off your lists, is not offered again for 180 days, and cannot be sent a second time from the app.
6. After 7 days without a reply, the dashboard and the morning list remind you to follow up.
7. Record what happens next, so that **Analytics** can show which resume gets interviews.

The app does not log in to or scrape sites that forbid it, such as Indeed and LinkedIn, and never submits anything by itself. Greenhouse and Lever accept outside submissions only with a secret key created by the employer, and most employers do not give one to applicants.

## Your facts and resumes

`candidate/facts.json` is the single source for both resumes and every AI draft. The AI chooses which bullets to show and writes the summary and letter. It cannot change job titles, dates or certifications. It may reword a bullet, but a version that adds a number, tool or credential is thrown away, and you see the rest beside your original before you approve. You can edit the library in the app under **Resumes**. That copy is stored in the database and is used instead of the file.

To rebuild the files in `candidate/` after editing `facts.json`, run `python scripts/build_resumes.py`, then `scripts/export_pdfs.ps1` on a PC with Word.

## Look after it

- **Back up:** `docker compose exec -T db pg_dump -U jobhunter jobhunter > jobhunter-backup.sql`. Also keep a copy of `.env`: without `APP_SECRET`, saved employer keys and two-step sign-in cannot be read.
- **Update:** run the quick install command again. For a manual install, back up, copy the new files over, then run `docker compose up -d --build`.
- **Forgot your password:** `docker compose exec web python -m app.admin reset-password`
- **Lost your authenticator:** `docker compose exec web python -m app.admin disable-mfa`
- **See problems:** `docker compose logs --tail 100 web worker`

## Tests

GitHub Actions runs the tests on every push. It also installs the app the way this page describes, uses it through a real browser, and checks the dependencies for known vulnerabilities.
