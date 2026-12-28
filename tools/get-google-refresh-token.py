#!/usr/bin/env python3
"""One-time helper: mint a Google Drive refresh token for InvoicePilot backups.

Usage:
    python3 tools/get-google-refresh-token.py <CLIENT_ID> <CLIENT_SECRET>

Opens your browser for Google consent (drive.file scope only: the app
can access just the files it creates), then prints the refresh token
to put in the backend's GOOGLE_OAUTH_REFRESH_TOKEN env var on Vercel.

Prerequisites (see BACKUP-SETUP.md): Google Cloud project with the
Drive API enabled, OAuth consent screen published to "In production"
(otherwise the refresh token expires in 7 days), and a Desktop-app
OAuth client.
"""
import json
import sys
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

SCOPE = 'https://www.googleapis.com/auth/drive.file'
REDIRECT_PORT = 8765
REDIRECT_URI = f'http://127.0.0.1:{REDIRECT_PORT}/'


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    client_id, client_secret = sys.argv[1], sys.argv[2]

    auth_url = 'https://accounts.google.com/o/oauth2/v2/auth?' + urllib.parse.urlencode({
        'client_id': client_id,
        'redirect_uri': REDIRECT_URI,
        'response_type': 'code',
        'scope': SCOPE,
        'access_type': 'offline',
        'prompt': 'consent',
    })

    code_holder = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            code_holder['code'] = (params.get('code') or [None])[0]
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(b'<h2>Done - you can close this tab and return to the terminal.</h2>')

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', REDIRECT_PORT), Handler)
    print('Opening browser for Google consent...')
    print('If it does not open, visit:\n', auth_url)
    webbrowser.open(auth_url)
    server.handle_request()

    code = code_holder.get('code')
    if not code:
        print('No authorization code received.')
        sys.exit(1)

    body = urllib.parse.urlencode({
        'client_id': client_id,
        'client_secret': client_secret,
        'code': code,
        'grant_type': 'authorization_code',
        'redirect_uri': REDIRECT_URI,
    }).encode('utf-8')
    request = urllib.request.Request(
        'https://oauth2.googleapis.com/token',
        data=body,
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        tokens = json.loads(response.read())

    refresh_token = tokens.get('refresh_token')
    if not refresh_token:
        print('Google returned no refresh token. Response keys:', list(tokens))
        print('Revoke prior access at https://myaccount.google.com/permissions and retry.')
        sys.exit(1)

    print('\nRefresh token (put this in Vercel backend env GOOGLE_OAUTH_REFRESH_TOKEN):\n')
    print(refresh_token)


if __name__ == '__main__':
    main()
