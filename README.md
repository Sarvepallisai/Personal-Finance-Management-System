# PFMS · Personal Finance Management System

PFMS is a local Django web app for tracking loan installments, rent, and bills. Use the monthly schedule to see **what’s due, what you’ve paid, and how much you still need to arrange by each date**.

You can add a credit card bill before the statement arrives. Its due date appears on the calendar immediately, and its amount enters the totals once you know it.

You confirm payments manually. PFMS never connects to a bank or moves money.

[Quick start](#quick-start) · [Try the demo](#try-the-demo) · [How it works](#how-it-works) · [Testing](#testing)

## Features

| Area | What you can do |
| --- | --- |
| Payment schedule | Add one-time, monthly, quarterly, or yearly payments with fixed, estimated, or unknown amounts. |
| Dashboard and calendar | Review the monthly timeline, category breakdown, and cash needed over the next 7 and 30 days. See earlier unconfirmed payments separately. |
| Loans | Track equated monthly installments (EMIs), record partial payments, and undo individual confirmations. |
| Reminders | Set alerts before, on, and after a due date. Snooze reminders for a single payment. |
| Reports | Review forecasts, download CSV reports, print a payment plan, or export account data as JSON. |
| Languages | Switch between English, Telugu, and Hindi. |

## Quick start

You’ll need Git and Python 3.12 or 3.13. These steps use a fresh clone on macOS or Linux.

### 1. Install dependencies

```bash
git clone https://github.com/Sarvepallisai/Personal_Finance_Management_System.git
cd Personal_Finance_Management_System
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 2. Create the local configuration

Run this once to generate a random Django secret key. Skip this step if you already have a configured `.env` file.

```bash
python - <<'PY'
import secrets

with open(".env", "x") as config:
    print("SECRET_KEY=" + secrets.token_urlsafe(50), file=config)
    print("DEBUG=True", file=config)
PY
```

Keep `.env`, `db.sqlite3`, backups, and personal exports private. Use debug mode only for local development.

### 3. Start the app

```bash
python manage.py migrate
python manage.py load_demo_data --create-demo-user
python manage.py runserver
```

Open [http://127.0.0.1:8000/](http://127.0.0.1:8000/) and sign in as `demo@pfms.local`. The terminal prints the generated password **once**, when it creates the demo account.

To start with an empty account, skip the `load_demo_data` command and select **Create an account** on the sign-in page.

## Try the demo

The [sample data](payments/demo.py) includes six commitments. Use the partially paid credit card bill to see how PFMS handles a payment made in two parts.

1. Go to **Payments → Monthly schedule** and select the month before you loaded the demo.
2. Open **Credit card bill** on the 18th. The sample bill shows ₹7,450 due, ₹3,000 confirmed, and ₹4,450 remaining.
3. Confirm the remaining ₹4,450. The status changes to **Paid** and the history shows both confirmations.
4. Select **Undo** beside the latest confirmation. The bill returns to **Partially paid** and the original ₹3,000 stays confirmed.

## How it works

Django renders HTML templates and stores records in SQLite. Bootstrap provides the layout, and JavaScript uses Chart.js to draw the payment timeline and category breakdown.

The [payment model](payments/models.py) separates a recurring plan from its due dates and the amounts paid against each one.

```mermaid
erDiagram
    Commitment ||--o{ PaymentOccurrence : schedules
    PaymentOccurrence ||--o{ PaymentConfirmation : receives
```

- **Scheduling.** The [date calculator](payments/scheduling.py) uses the original due day each month. A payment due on January 31 falls on February 28 in a non-leap year and returns to March 31.
- **Payment history.** The [payment service](payments/services.py) marks an undone confirmation as reversed. The history retains the entry while totals exclude it.
- **Reporting.** The [forecast](reports/analytics.py) counts bills with unknown amounts separately. [Loan progress](payments/loan_stats.py) measures installments paid and remaining. It does not calculate the lender’s outstanding principal.

## Local reminders

PFMS checks reminders when you open the app. For automatic checks every minute, run this in a second terminal from the project folder while your computer stays awake.

```bash
source .venv/bin/activate
python manage.py process_reminders --loop 60
```

In-app reminders appear under the bell icon. Demo email goes to `sent_emails/` and simulated SMS goes to `sent_sms/sms_log.txt`. Neither channel sends messages to real recipients.

## Testing

PFMS v1.1 passed **210 automated tests** on Python 3.12 with Django 5.2.20. Run the checks from the project folder with the virtual environment active.

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py check_integrity
python manage.py check_translations
python manage.py test
```

Django runs the tests in a separate database. The integrity check examines the local payment records. The translation check flags missing strings in the Telugu and Hindi catalogs.

## Local development notes

- PFMS displays Indian rupees and uses the Asia/Kolkata time zone.
- Some styles, fonts, icons, and charts need internet access because they load from CDNs.
- Press **Ctrl+C** in each terminal to stop the running processes. To start the app again, activate `.venv` and run `python manage.py runserver`.
