# InvoicePilot auto-backup setup (Google Drive)

Daily at 02:00 IST the Vercel Schedule `daily-backup` (defined in
`Frontend/vercel.json` under `schedules`, timezone Asia/Kolkata;
legacy `crons` did not fire) calls the frontend route
`/api/cron/backup`, which asks the backend to build a complete backup
bundle (invoices JSON, customers/items JSON + CSV, allocations, schema
snapshot, checksum manifest) in one transaction and upload it,
unencrypted, to a private folder in your Google Drive.
Retention: 30 daily, 8 weekly, 12 monthly backups; older ones are
deleted automatically.

Auth uses user OAuth with the narrow `drive.file` scope (the app can
only see files it created). A service account does **not** work with a
personal Gmail Drive: service accounts have zero storage quota and
cannot own files there.

## One-time setup

### 1. Google Cloud project + Drive API
1. Go to https://console.cloud.google.com and create a project, e.g.
   `invoicepilot-backup`.
2. **APIs & Services → Library** → search **Google Drive API** → **Enable**.

### 2. OAuth consent screen — publish it
1. **Google Auth Platform → Branding**: app name `InvoicePilot Backup`,
   your email as support/contact.
2. **Audience**: user type **External**, then click **Publish app** so
   the status is **In production**.
   - This step is critical: while the app is in *Testing*, Google
     expires refresh tokens after **7 days** and backups silently stop.
   - `drive.file` is a non-sensitive scope, so publishing needs no
     Google review.
3. **Data access**: add scope `https://www.googleapis.com/auth/drive.file`.

### 3. OAuth client
1. **APIs & Services → Credentials → Create credentials → OAuth client ID**.
2. Application type: **Desktop app**. Create it and copy the
   **Client ID** and **Client secret**.

### 4. Mint the refresh token
On your computer, from the repo root:

```bash
python3 tools/get-google-refresh-token.py <CLIENT_ID> <CLIENT_SECRET>
```

Approve access in the browser. The script prints a refresh token.

### 5. Env vars on Vercel
Backend project:
- `GOOGLE_OAUTH_CLIENT_ID`
- `GOOGLE_OAUTH_CLIENT_SECRET`
- `GOOGLE_OAUTH_REFRESH_TOKEN`
- `GOOGLE_DRIVE_FOLDER_ID` (optional; unset = app creates/finds an
  "InvoicePilot Backups" folder)
- `BACKUP_ALERT_WEBHOOK_URL` (optional; POSTed JSON on success/failure)

Frontend project:
- `CRON_SECRET` — any long random string. Vercel Schedules sends it as a
  Bearer token; the cron route rejects calls without it.

Redeploy both projects after adding env vars.

## Verify
- Dry run (builds the bundle, uploads nothing):
  `POST <backend-url>/api/backup/run?dry_run=1` with header
  `X-API-Key: <BACKEND_API_SECRET>`.
- Real run: same URL without `dry_run`, or open
  `<frontend-url>/api/cron/backup` with header
  `Authorization: Bearer <CRON_SECRET>`.
- Check the **InvoicePilot Backups** folder in Google Drive for
  `invoicepilot-backup-YYYYMMDD-HHMMSS.zip`.
- Restore test: download a zip, import customers.csv → items.csv →
  invoices.json into a scratch database (see README-restore.txt in
  the zip). Do this monthly.

## Security notes
- The bundle is **not encrypted** (by choice, for simple restore). It
  contains customer phone numbers and full financial history.
- Keep the Drive folder private (never share it, never "anyone with
  the link"), keep 2FA on the Google account, and treat the refresh
  token like a password: anyone holding it can read/write the backup
  files the app created (nothing else in your Drive).
- If the token leaks: revoke at https://myaccount.google.com/permissions,
  mint a new one with the helper script, update Vercel.


Note: `/api/cron/` is exempted in the frontend Auth0 middleware
(schedule calls have no user session); the route itself verifies
the `CRON_SECRET` bearer token. The Ledger "Last backup" chip turns
amber if no backup lands for 36 hours.
