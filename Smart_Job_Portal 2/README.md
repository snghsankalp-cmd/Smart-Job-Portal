# CareerVerse AI — Smart Job Portal (completed edition)

A Flask project for candidate job search, recruiter posting and admin management. The candidate and administrator have independent login pages and permission checks. Recruiter is a third, optional role.

## Open on your Mac (VS Code)

1. Extract the ZIP and open the **Smart_Job_Portal** folder (the folder with `app.py`).
2. In VS Code, open Terminal → New Terminal. Run:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export ADMIN_USERNAME=admin
read -s "ADMIN_PASSWORD?Choose an admin password of at least 12 characters: "
echo
export ADMIN_PASSWORD
python app.py
```

The `read -s` syntax above is for the default macOS zsh shell. If using bash instead, use `read -s -p "Choose admin password: " ADMIN_PASSWORD; echo; export ADMIN_PASSWORD`.

3. Open **http://127.0.0.1:5001**. Use the same terminal to stop (Ctrl+C) or restart the app.

### Login addresses
- Candidate: `/login` (register at `/register`).
- Admin: `/admin-login` (only the username and password set by the deployment owner).
- Recruiter: `/recruiter-login` (register at `/recruiter-register`).

The admin login cannot be created from a public registration form. No default admin password is bundled. Candidate and recruiter accounts cannot access admin routes.

Save the private recovery code displayed after registration. **Forgot Login ID** (`/forgot-id`) recovers the registered email using that code. **Forgot Password** (`/forgot-password`) sets a new password and issues a replacement recovery code; the old code and existing login sessions are invalidated. No email/SMS provider is required. A signed-in account can generate a replacement using its current password. Older accounts with pre-upgrade recovery codes should generate a fresh code in their profile to use ID recovery; their existing code still works for password reset with their registered email. Losing both the code and access to the account requires owner-assisted recovery. The **Admin Recovery** page (`/admin-recovery`) explains changing the deployment environment variables and restarting; public recovery never reveals or changes privileged credentials. There is no email verification or recruiter identity verification; for public production, add verification, rate limiting, abuse monitoring and a secure email recovery service.

## Deploy on Render

Use a new Git branch or backup before replacing your existing deployment. Copy the contents of the extracted `Smart_Job_Portal` folder into the root of the repository (or configure the Render root directory to `Smart_Job_Portal` when the repository contains the folder itself). The working directory must contain `requirements.txt` and `app.py`.

- Runtime: Python
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn --workers 1 --threads 4 app:app`
- Health check path: `/health`
- Environment variables:
  - `SECRET_KEY`: unique long random string, generated with `python3 -c "import secrets; print(secrets.token_hex(32))"`
  - `ADMIN_USERNAME`: your private admin username
  - `ADMIN_PASSWORD`: strong private password of at least 12 characters
  - `DATABASE_URL`: internal PostgreSQL connection URL from your own Render PostgreSQL database. Do not publish it or commit it to Git.
  - `SEED_DEMO_JOBS`: set `false` for no demonstration listings on a fresh database; default `true` seeds 20 explicitly labeled sample listings. Upgrading a previous four-job database adds missing sample listings once, preserving existing jobs and applications.
  - `SUPPORT_EMAIL`: optional support email for the Contact page.

The app creates its new tables automatically. It supports SQLite locally and PostgreSQL via SQLAlchemy/psycopg on Render. A persistent database is important: SQLite on an ephemeral hosting file system may be lost when the service redeploys or restarts. Choose and maintain a PostgreSQL plan appropriate to your account. The app stores resumes privately in the database rather than relying on public file uploads. Only their owners and staff authorized for the relevant application can download them. Do not share the database URL.

## Important upgrade and data notes

- This build preserves the CareerVerse brand and attribution and uses an updated, responsive dark interface.
- The old archive contained an SQLite database with plaintext user passwords, ambiguous name-keyed applications and profiles shared across users. That old database and Git history are **not included**. Neither the live data nor the old database is overwritten by this ZIP.
- This edition uses new table names beginning with `cv_` (and a different local SQLite filename). A fresh installation starts with fresh accounts. If you need live user data, back up your original database and arrange a separate authorized data migration before redeploying; ambiguous old applications must be reconciled first. Never publish the old database.
- Users can edit personal profiles and upload a private resume; the old public photo upload is replaced by a generated initial avatar to avoid exposing uploaded files.
- Resume AI and Career Bot are local **rule-based** tools: no external LLM, paid API or verified employer ATS integration. Resume results are checklist feedback only.
- Sample jobs are clearly marked demonstrations, not real vacancies. An admin or recruiter can post actual authorized jobs or close sample jobs.
- The supplied school-project app is not a production-grade recruiting platform. Before a public launch, have a security review, enable database backups and account/recruiter verification, and add monitoring and login rate limiting.

## Tests

```bash
python -m unittest discover -s tests -v
```

Includes tests for separate admin/candidate/recruiter authorization, candidate and recruiter account isolation, job posting/search, duplicate application prevention, private resume access, application status updates, login ID recovery, password reset, recovery code rotation and CSRF rejection. Tests use isolated temporary SQLite databases. PostgreSQL integration must be verified against the actual hosting database.
