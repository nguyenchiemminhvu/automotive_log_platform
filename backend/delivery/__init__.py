"""Sends a session report to email (Microsoft Graph or SMTP) and Teams.

The browser builds the report, so each request uploads the finished HTML.
"""


class DeliveryError(Exception):
    """A send failed for a reason worth showing to the user."""
