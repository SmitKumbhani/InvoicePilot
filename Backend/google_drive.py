"""Minimal Google Drive client for backups (stdlib only).

Auth is user OAuth with a long-lived refresh token and the narrow
``drive.file`` scope: the app can only see files it created itself.
A service account cannot be used with a personal Gmail Drive because
service accounts have zero storage quota and cannot own files there.

Required env vars (backend deployment):
  GOOGLE_OAUTH_CLIENT_ID
  GOOGLE_OAUTH_CLIENT_SECRET
  GOOGLE_OAUTH_REFRESH_TOKEN
Optional:
  GOOGLE_DRIVE_FOLDER_ID   folder to upload into; when unset, an
                           app-created "InvoicePilot Backups" folder
                           is found or created.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

TOKEN_URL = 'https://oauth2.googleapis.com/token'
DRIVE_API = 'https://www.googleapis.com/drive/v3'
DRIVE_UPLOAD = 'https://www.googleapis.com/upload/drive/v3'
BACKUP_FOLDER_NAME = 'InvoicePilot Backups'
BACKUP_NAME_PATTERN = re.compile(r'^invoicepilot-backup-(\d{8})-(\d{6})\.zip$')


class DriveError(RuntimeError):
    pass


def _request(url, method='GET', headers=None, body=None, timeout=60):
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')[:500]
        raise DriveError(f'Google Drive request failed ({exc.code}): {detail}') from exc
    except urllib.error.URLError as exc:
        raise DriveError(f'Google Drive request failed: {exc.reason}') from exc
    return json.loads(payload) if payload else {}


def get_access_token():
    client_id = os.environ.get('GOOGLE_OAUTH_CLIENT_ID', '').strip()
    client_secret = os.environ.get('GOOGLE_OAUTH_CLIENT_SECRET', '').strip()
    refresh_token = os.environ.get('GOOGLE_OAUTH_REFRESH_TOKEN', '').strip()
    missing = [
        name
        for name, value in (
            ('GOOGLE_OAUTH_CLIENT_ID', client_id),
            ('GOOGLE_OAUTH_CLIENT_SECRET', client_secret),
            ('GOOGLE_OAUTH_REFRESH_TOKEN', refresh_token),
        )
        if not value
    ]
    if missing:
        raise DriveError(f"Missing env vars: {', '.join(missing)}")

    body = urllib.parse.urlencode({
        'client_id': client_id,
        'client_secret': client_secret,
        'refresh_token': refresh_token,
        'grant_type': 'refresh_token',
    }).encode('utf-8')
    result = _request(
        TOKEN_URL,
        method='POST',
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
        body=body,
    )
    token = result.get('access_token')
    if not token:
        raise DriveError('Google token refresh returned no access token')
    return token


def _auth_headers(token):
    return {'Authorization': f'Bearer {token}'}


def ensure_backup_folder(token):
    configured = os.environ.get('GOOGLE_DRIVE_FOLDER_ID', '').strip()
    if configured:
        return configured

    query = urllib.parse.urlencode({
        'q': (
            f"name = '{BACKUP_FOLDER_NAME}' "
            "and mimeType = 'application/vnd.google-apps.folder' "
            'and trashed = false'
        ),
        'fields': 'files(id,name)',
        'pageSize': '10',
    })
    result = _request(f'{DRIVE_API}/files?{query}', headers=_auth_headers(token))
    files = result.get('files') or []
    if files:
        return files[0]['id']

    created = _request(
        f'{DRIVE_API}/files',
        method='POST',
        headers={**_auth_headers(token), 'Content-Type': 'application/json'},
        body=json.dumps({
            'name': BACKUP_FOLDER_NAME,
            'mimeType': 'application/vnd.google-apps.folder',
        }).encode('utf-8'),
    )
    return created['id']


def upload_backup(token, folder_id, filename, content):
    boundary = 'invoicepilot-backup-boundary'
    metadata = json.dumps({'name': filename, 'parents': [folder_id]}).encode('utf-8')
    body = b''.join([
        f'--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n'.encode(),
        metadata,
        f'\r\n--{boundary}\r\nContent-Type: application/zip\r\n\r\n'.encode(),
        content,
        f'\r\n--{boundary}--\r\n'.encode(),
    ])
    return _request(
        f'{DRIVE_UPLOAD}/files?uploadType=multipart&fields=id,name,size,webViewLink',
        method='POST',
        headers={
            **_auth_headers(token),
            'Content-Type': f'multipart/related; boundary={boundary}',
        },
        body=body,
        timeout=120,
    )


def list_backups(token, folder_id):
    query = urllib.parse.urlencode({
        'q': f"'{folder_id}' in parents and trashed = false",
        'fields': 'files(id,name,createdTime,size)',
        'pageSize': '1000',
        'orderBy': 'name desc',
    })
    result = _request(f'{DRIVE_API}/files?{query}', headers=_auth_headers(token))
    backups = []
    for entry in result.get('files') or []:
        match = BACKUP_NAME_PATTERN.match(entry.get('name') or '')
        if not match:
            continue
        taken_at = datetime.strptime(
            f"{match.group(1)}-{match.group(2)}", '%Y%m%d-%H%M%S'
        )
        backups.append({**entry, 'takenAt': taken_at})
    backups.sort(key=lambda item: item['takenAt'], reverse=True)
    return backups


def select_backups_to_keep(backups, keep_daily=14, keep_weekly=8, keep_monthly=12):
    """Grandfather-father-son retention over newest-first backups."""
    keep = set()
    for backup in backups[:keep_daily]:
        keep.add(backup['id'])

    seen_weeks = set()
    for backup in backups:
        iso = backup['takenAt'].isocalendar()
        week_key = (iso[0], iso[1])
        if week_key in seen_weeks:
            continue
        seen_weeks.add(week_key)
        if len(seen_weeks) <= keep_weekly:
            keep.add(backup['id'])

    seen_months = set()
    for backup in backups:
        month_key = (backup['takenAt'].year, backup['takenAt'].month)
        if month_key in seen_months:
            continue
        seen_months.add(month_key)
        if len(seen_months) <= keep_monthly:
            keep.add(backup['id'])

    return keep


def prune_backups(token, folder_id):
    backups = list_backups(token, folder_id)
    keep = select_backups_to_keep(backups)
    deleted = []
    for backup in backups:
        if backup['id'] in keep:
            continue
        _request(
            f"{DRIVE_API}/files/{backup['id']}",
            method='DELETE',
            headers=_auth_headers(token),
        )
        deleted.append(backup['name'])
    return {'kept': len(keep), 'deleted': deleted}


def upload_and_prune(filename, content):
    token = get_access_token()
    folder_id = ensure_backup_folder(token)
    uploaded = upload_backup(token, folder_id, filename, content)
    retention = prune_backups(token, folder_id)
    return {'file': uploaded, 'folderId': folder_id, 'retention': retention}
