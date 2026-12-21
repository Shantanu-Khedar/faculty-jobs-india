# Faculty Jobs India

A website that lists Professor, Associate Professor, Assistant Professor and guest/contract faculty posts at government universities, government and aided colleges, state commissions and central institutes across India, read every day from official websites. Every post says how long it is still open, worked out from the notice itself.

Site: https://shantanu-khedar.github.io/faculty-jobs-india/

| Page | What it shows |
|---|---|
| `index.html` | Home: open posts, closing soon and new this week, your default view |
| `jobs.html` | Every post with filters (state, subject, post, type, govt/aided/private, open/closed) |
| `closing.html` | Last dates and walk-in dates as a calendar, with calendar downloads |
| `institutions.html` | Every university and college read, and whether its site worked |
| `saved.html` | My list: posts you marked (Interested, Applied, Interview…) with notes, kept in your browser |
| `status.html` | How the daily checks went, sites to open by hand, the monthly website check |
| `about.html` | How it works, what each status means, and the maintenance guide |

## How it updates

| Workflow | Runs | Does |
|---|---|---|
| **Daily notice check** (`update.yml`) | GitHub's servers, 06:47 IST | `check_notices.py --group main`: reads every source not marked `"runOn": "india"` → `notices.json` |
| **India check** (`india.yml`) | a self-hosted runner in India (your Mac, or any Linux machine), 10:17 IST or when it is next awake | `check_notices.py --group india`: sites that refuse connections from abroad, plus any that failed on GitHub → `india.json` |
| **Build website data** (`site.yml`) | after each check, and 21:07 IST | `build_site.py`: merges both, folds duplicates, works out each post's dates → `data/jobs.json`, `data/archive.json`, `data/status.json`, `feed.xml`, `deadlines.ics`; opens a GitHub issue if a check stops |
| **Website audit** (`audit.yml`) | 1st of each month, on the runner in India | `audit_sites.py`: checks that every listed address is still that institution's site → `audit.json` (shown on the Status page) |

For each notice the checker reads the PDF (scanned PDFs by OCR: tesseract in English and Hindi on GitHub, macOS text recognition on the Mac) or the notice page, and records the last date, walk-in date, the notice's own date (from "Dated …", the file name or address, the date beside it on the website, or the PDF's details), subjects, posts, type of appointment, advertisement number, pay and how to apply.

Settings are in `site-config.json` (default view, problem alerts, how long a notice without a last date counts as open). Institutions are in `sources.json`. The About page explains every field.

## The runner in India

Set up once: GitHub **Settings → Actions → Runners → New self-hosted runner**, pick the computer's system, run the commands shown (they include a one-time token), then `./svc.sh install` and `./svc.sh start` so it starts by itself. Keep **Settings → Actions → General → Require approval for all external contributors** on, and never approve a workflow run from a stranger's pull request. The workflows download only this repository's code and a private copy of Python (`uv`) into the runner's folder. To remove it: `./svc.sh stop`, `./svc.sh uninstall`, remove the runner in Settings, delete the folder.

Reading is automatic and best-effort: always open the official notice before applying.
