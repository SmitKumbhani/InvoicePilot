"""InvoicePilot backend entrypoint.

The implementation lives in small modules:
- db.py              database connection
- common.py          shared parsing/streaming helpers
- errors.py          shared error responses
- migrations.py      startup schema migrations
- payment_schema.py  payment schema resolution
- allocations.py     payment allocation engine
- invoice_helpers.py invoice validation/detail/numbering
- routes/            API blueprints (customers, items, invoices,
                     invoice_transfer, payments)
"""
import hmac
import os

from flask import Flask, jsonify, request
from flask_cors import CORS

from errors import internal_error, not_found
from migrations import run_startup_migrations
from routes.customers import bp as customers_bp
from routes.invoice_transfer import bp as invoice_transfer_bp
from routes.invoices import bp as invoices_bp
from routes.items import bp as items_bp
from routes.backup import bp as backup_bp
from routes.payments import bp as payments_bp

app = Flask(__name__)
CORS(app)


@app.before_request
def verify_backend_api_secret():
    if request.method == 'OPTIONS':
        return None
    expected_secret = os.environ.get('BACKEND_API_SECRET', '').strip()
    if not expected_secret:
        return None
    provided_secret = request.headers.get('X-API-Key', '').strip()
    if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
        return jsonify({'error': 'Unauthorized'}), 401


@app.before_request
def log_request_info():
    app.logger.debug('Request: %s %s', request.method, request.path)


@app.after_request
def log_response_info(response):
    app.logger.debug('Response: %s %s', response.status_code, request.path)
    return response


app.before_request(run_startup_migrations)

app.register_blueprint(customers_bp)
app.register_blueprint(items_bp)
app.register_blueprint(invoices_bp)
app.register_blueprint(invoice_transfer_bp)
app.register_blueprint(payments_bp)
app.register_blueprint(backup_bp)

app.register_error_handler(404, not_found)
app.register_error_handler(500, internal_error)


if __name__ == '__main__':
    app.run(debug=True, port=5001)
