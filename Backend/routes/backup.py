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
from google_drive import DriveError, upload_and_prune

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
