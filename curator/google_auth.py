"""Google OAuth helper for separate Drive and YouTube upload tokens."""

import sys

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from .config import Config

SERVICES = {
    "youtube": ["https://www.googleapis.com/auth/youtube.upload"],
    "drive": ["https://www.googleapis.com/auth/drive.file"],
}


def token_path(config: Config, service_name: str):
    if service_name == "youtube":
        return config.youtube_token
    if service_name == "drive":
        return config.drive_token
    raise KeyError(service_name)


def connect(config: Config, service_name: str, *, force_reauth: bool = False) -> Credentials:
    """Reuse or refresh saved credentials, or run local browser consent flow."""
    scopes = SERVICES[service_name]
    path = token_path(config, service_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    creds = None
    if path.exists() and not force_reauth:
        creds = Credentials.from_authorized_user_file(str(path), scopes)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            path.write_text(creds.to_json(), encoding="utf-8")
            return creds
        except RefreshError as exc:
            if not sys.stdin.isatty():
                raise RuntimeError(
                    f"Google {service_name} token at {path} expired or was revoked ({exc}). "
                    "Re-run `python -m curator.run --auth` locally (and publish your Google OAuth "
                    "consent screen to Production in Google Cloud Console so tokens do not expire every 7 days)."
                ) from exc
            print(f"Saved {service_name} token expired/revoked; opening browser to re-authenticate...")
            creds = None

    if not config.client_secret.exists():
        raise FileNotFoundError(
            f"Put your Google OAuth desktop client JSON at {config.client_secret}"
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(config.client_secret), scopes)
    creds = flow.run_local_server(port=0, prompt="consent")
    path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def connect_all(config: Config) -> None:
    print("Sign-in 1 of 2: YouTube (youtube.upload scope only).")
    connect(config, "youtube", force_reauth=True)
    print(f"Saved YouTube token at {config.youtube_token}")
    print("Sign-in 2 of 2: Google Drive (drive.file scope only).")
    connect(config, "drive", force_reauth=True)
    print(f"Saved Drive token at {config.drive_token}")


def service(config: Config, api: str, version: str):
    from googleapiclient.discovery import build

    service_name = "youtube" if api == "youtube" else "drive"
    creds = connect(config, service_name)
    return build(api, version, credentials=creds)
