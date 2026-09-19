"""Service-account credentials -> androidpublisher client (PRD §7).

One-time human setup (see README): create a service account + JSON key in
Google Cloud Console, then invite the SA email in Play Console -> Users and
permissions with the app permissions needed for the target track.
"""
from __future__ import annotations

from pathlib import Path

from google.oauth2 import service_account
from googleapiclient.discovery import build

from ..errors import CredentialError

SCOPE = "https://www.googleapis.com/auth/androidpublisher"
_ENV_VAR = "PLAY_SERVICE_ACCOUNT_JSON"
_SETUP_HINT = (f"set {_ENV_VAR} in .env to the service-account JSON key file "
               f"(Google Cloud Console -> IAM -> Service Accounts -> Keys)")


def load_credentials(service_account_json: str):
    """Reads the SA key file. Every way it can fail — unset, absent, not a file,
    unreadable, not valid key JSON — is one CredentialError, which classify()
    maps to AUTH so both `plan` and `deploy` exit 3 with this message instead of
    a traceback or an unexplained exit 1."""
    if not service_account_json.strip():
        raise CredentialError(f"{_ENV_VAR} is not set — {_SETUP_HINT}")
    p = Path(service_account_json)
    if not p.exists():
        raise CredentialError(
            f"service-account key file {service_account_json} does not exist — {_SETUP_HINT}")
    if not p.is_file():
        raise CredentialError(
            f"service-account key path {service_account_json} is not a file — {_SETUP_HINT}")
    try:
        return service_account.Credentials.from_service_account_file(str(p), scopes=[SCOPE])
    except OSError as e:
        raise CredentialError(
            f"service-account key file {service_account_json} cannot be read: {e}") from None
    except (ValueError, KeyError) as e:
        # from_service_account_file raises ValueError for malformed JSON and for
        # key JSON missing client_email / private_key.
        raise CredentialError(
            f"service-account key file {service_account_json} is not a valid service-account "
            f"key: {e}") from None


def make_client(service_account_json: str):
    """Returns the discovery-built androidpublisher v3 service. All executor
    calls go through this."""
    creds = load_credentials(service_account_json)
    return build("androidpublisher", "v3", credentials=creds, cache_discovery=False)
