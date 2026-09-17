"""Service-account credentials -> androidpublisher client (PRD §7).

One-time human setup (see README): create a service account + JSON key in
Google Cloud Console, then invite the SA email in Play Console -> Users and
permissions with the app permissions needed for the target track.
"""
from __future__ import annotations

from google.oauth2 import service_account
from googleapiclient.discovery import build

SCOPE = "https://www.googleapis.com/auth/androidpublisher"


def make_client(service_account_json: str):
    """Returns the discovery-built androidpublisher v3 service. All executor
    calls go through this."""
    creds = service_account.Credentials.from_service_account_file(
        service_account_json, scopes=[SCOPE])
    return build("androidpublisher", "v3", credentials=creds, cache_discovery=False)
