"""Shared error responses."""
from flask import current_app, jsonify


def not_found(error):
    return jsonify({'error': 'Not Found'}), 404

def internal_error(error):
    current_app.logger.error('Server Error: %s', error)
