"""Daily auto-backup endpoint.

POST /api/backup/run            build the bundle and upload to Drive
POST /api/backup/run?dry_run=1  build only, return the manifest

Access is gated by the existing BACKEND_API_SECRET check in app.py;
the Vercel Cron route in the frontend is the intended caller.
Set BACKUP_ALERT_WEBHOOK_URL to POST a JSON alert on failure
(and a small confirmation on success).
"""
import json
import os
import urllib.request

from flask import Blueprint, jsonify, request

from backup_bundle import build_backup_zip
from backup_restore import RestoreError, parse_backup_zip, restore_backup
from datetime import datetime, timezone

from google_drive import (
    DriveError,
    ensure_backup_folder,
    get_access_token,
    list_backups,
    upload_and_prune,
)

bp = Blueprint('backup', __name__)


def _alert(payload):
    url = os.environ.get('BACKUP_ALERT_WEBHOOK_URL', '').strip()
    if not url:
        return
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            method='POST',
            headers={'Content-Type': 'application/json'},
        )
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass


@bp.route('/api/backup/run', methods=['POST'])
def run_backup():
    dry_run = request.args.get('dry_run') in ('1', 'true', 'yes')
    try:
        filename, content, manifest = build_backup_zip()
        if dry_run:
            return jsonify({
                'ok': True,
                'dryRun': True,
                'filename': filename,
                'bytes': len(content),
                'manifest': manifest,
            })

        result = upload_and_prune(filename, content)
        _alert({
            'app': 'InvoicePilot',
            'event': 'backup_succeeded',
            'filename': filename,
            'bytes': len(content),
            'counts': manifest['counts'],
        })
        return jsonify({
            'ok': True,
            'filename': filename,
            'bytes': len(content),
            'counts': manifest['counts'],
            'driveFileId': result['file'].get('id'),
            'retention': result['retention'],
        })
    except DriveError as exc:
        _alert({'app': 'InvoicePilot', 'event': 'backup_failed', 'error': str(exc)})
        return jsonify({'ok': False, 'error': str(exc)}), 502
    except Exception as exc:
        _alert({'app': 'InvoicePilot', 'event': 'backup_failed', 'error': str(exc)})
        return jsonify({'ok': False, 'error': 'Backup failed'}), 500


def _uploaded_zip():
    upload = request.files.get('file')
    if upload is None:
        raise RestoreError('No file uploaded')
    return upload.filename or 'backup.zip', upload.read()


@bp.route('/api/backup/restore/preview', methods=['POST'])
def restore_preview():
    try:
        filename, content = _uploaded_zip()
        data = parse_backup_zip(content)
        return jsonify({
            'ok': True,
            'filename': filename,
            'exportedAt': data['exportedAt'],
            'counts': data['counts'],
        })
    except RestoreError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400


@bp.route('/api/backup/restore', methods=['POST'])
def restore_run():
    mode = request.form.get('mode', '')
    if request.form.get('confirm') != 'RESTORE':
        return jsonify({'ok': False, 'error': 'Type RESTORE to confirm'}), 400
    if mode not in ('replace', 'merge'):
        return jsonify({'ok': False, 'error': "Mode must be 'replace' or 'merge'"}), 400
    try:
        filename, content = _uploaded_zip()
        data = parse_backup_zip(content)

        # Safety net: back up the current state to Drive first.
        # If this fails, abort before touching any data.
        safety_filename, safety_content, _manifest = build_backup_zip()
        safety_filename = safety_filename.replace(
            'invoicepilot-backup-', 'invoicepilot-prerestore-', 1
        )
        upload_and_prune(safety_filename, safety_content)

        counts = restore_backup(data, mode)
        _alert({
            'app': 'InvoicePilot',
            'event': 'restore_completed',
            'mode': mode,
            'sourceFile': filename,
            'safetyBackup': safety_filename,
            'counts': counts,
        })
        return jsonify({
            'ok': True,
            'mode': mode,
            'counts': counts,
            'safetyBackup': safety_filename,
        })
    except RestoreError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    except DriveError as exc:
        return jsonify({
            'ok': False,
            'error': f'Pre-restore safety backup failed, restore aborted: {exc}',
        }), 502
    except Exception as exc:
        _alert({'app': 'InvoicePilot', 'event': 'restore_failed', 'error': str(exc)})
        return jsonify({'ok': False, 'error': 'Restore failed; no changes were kept'}), 500


@bp.route('/api/backup/status', methods=['GET'])
def backup_status():
    """Newest regular backup in Drive and how old it is.

    Lets the UI warn when the daily cron has silently stopped:
    stale means no backup in the last 36 hours.
    """
    try:
        token = get_access_token()
        folder_id = ensure_backup_folder(token)
        backups = list_backups(token, folder_id)
    except DriveError as exc:
        return jsonify({'ok': False, 'error': str(exc), 'stale': True}), 502

    if not backups:
        return jsonify({'ok': True, 'hasBackup': False, 'stale': True})

    newest = backups[0]
    taken_at = newest['takenAt'].replace(tzinfo=timezone.utc)
    age_hours = (datetime.now(timezone.utc) - taken_at).total_seconds() / 3600
    return jsonify({
        'ok': True,
        'hasBackup': True,
        'filename': newest['name'],
        'takenAt': taken_at.isoformat().replace('+00:00', 'Z'),
        'sizeBytes': int(newest.get('size') or 0),
        'ageHours': round(age_hours, 1),
        'stale': age_hours > 36,
        'backupCount': len(backups),
    })
