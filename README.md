# Ralph Castillo JobHunter 24/7

Candidate contact details are preconfigured: website `https://ralphcastillo.com` and email `Ralph.W.Castillo@gmail.com`. The supplied master CV is included at `candidate/Ralph_Castillo_CV_2026v4.pdf`; review it and correct the noted placeholders before relying on affected claims in applications.

A self-hosted Docker MVP for continuous discovery from public employer job-board feeds, job matching, application drafting, approval tracking, and a unified pipeline.

## Important platform boundary

This project does **not** scrape Indeed or LinkedIn, log into either account, use browser bots, bypass CAPTCHAs, or bulk-submit applications. Their terms restrict unauthorized automation. Use each site's own saved searches/job alerts, then add the official posting URL to this app. The public Greenhouse and Lever endpoints are used only for configured public job boards. Any future submission connector must be explicitly authorized by the employer/platform and separately enabled; approval in this app is not itself a submission.

## Install on your Docker host

1. Copy this folder to your Docker host.
2. Copy `.env.example` to `.env`.
3. Change `POSTGRES_PASSWORD` to a long random password. Do not expose port 8080 directly to the public internet; put it behind a VPN or HTTPS reverse proxy with authentication.
4. Add public Greenhouse board tokens and/or Lever site slugs to `.env` (comma-separated). Leave blank until configured.
5. Run:

   ```bash
   docker compose up -d --build
   docker compose logs -f web worker
   ```

6. Open `http://YOUR-DOCKER-HOST:8080` on your trusted network.
7. Visit **Profile & sources** to verify the candidate profile, website, and email. Replace the starter summary with verified CV facts. The current profile is a working seed, not a verified full CV.

## Continuous operation

The Celery worker runs scheduled scans every `SCAN_INTERVAL_MINUTES` (default 30). The dashboard's **Run scan now** button queues an immediate scan. The worker and database restart automatically with Docker. Keep the Docker host powered on and connected to the internet for 24/7 operation.

## Add public job sources

- Greenhouse: add the employer's public board token to `GREENHOUSE_BOARDS`.
- Lever: add the employer's public site slug to `LEVER_SITES`.
- Indeed / LinkedIn / other sites: use native job alerts and add the official posting URL and job details using **Add a job**. No credentials, cookies, or browser extensions are required.

The included connectors only retrieve public listing data. Employer-specific restrictions, work authorization, state eligibility, remote eligibility, compensation, and whether the role is still open must be checked on the official posting.

## Workflow

1. Discovery worker imports configured public-feed listings and deduplicates them.
2. Keyword scoring ranks roles against the candidate profile.
3. Open a job and review/edit the resume summary, cover letter, and application notes.
4. Click **One-click approve** to record that the package has been reviewed.
5. Complete submission on the employer's official application page. Track the status in the workspace.

The starter build does not claim to generate a fully tailored, fact-checked resume from a complete CV; upload the latest CV and verify every detail before using any draft. It does not automatically send applications.

## Backup and maintenance

- Database volume: `postgres_data`.
- Redis volume: `redis_data`.
- App data volume: `app_data`.
- Backup: `docker compose exec -T db pg_dump -U jobhunter jobhunter > jobhunter-backup.sql`.
- Upgrade: back up first, then `docker compose pull && docker compose up -d --build`.

## Production hardening before internet exposure

This is an initial functional MVP, not a hardened public SaaS. Before exposing it beyond a private LAN/VPN, add user authentication, HTTPS, CSRF protection, rate limiting, secrets management, audit logs, and restore-tested backups. Do not expose PostgreSQL or Redis ports. Use a strong unique database password.

## Planned next modules

- Secure login and multi-factor authentication.
- Resume file upload and verified fact library.
- Daily target and analytics dashboard.
- Email-alert ingestion and approved job-source adapters.
- DOCX/PDF resume and cover-letter export.
- Employer/ATS submission adapters only where written permission and supported authorization exist.
