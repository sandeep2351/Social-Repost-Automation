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


def _expired_token_message(service_name: str, path, detail: str) -> str:
    return (
        f"Google {service_name} token at {path} expired or was revoked ({detail}). "
        "Re-run `python -m curator.run --auth` locally, sync GitHub secrets "
        "(`./scripts/sync_github_secrets.sh`), and publish your Google OAuth "
        "consent screen to Production in Google Cloud Console so tokens do not expire every 7 days."
    )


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
    if creds and creds.expired:
        if creds.refresh_token:
            try:
                creds.refresh(Request())
                path.write_text(creds.to_json(), encoding="utf-8")
                return creds
            except RefreshError as exc:
                if not sys.stdin.isatty():
                    raise RuntimeError(_expired_token_message(service_name, path, str(exc))) from exc
                print(f"Saved {service_name} token expired/revoked; opening browser to re-authenticate...")
                creds = None
        else:
            if not sys.stdin.isatty():
                raise RuntimeError(
                    _expired_token_message(service_name, path, "missing refresh_token")
                )
            creds = None

    if not sys.stdin.isatty() and not force_reauth:
        raise RuntimeError(
            _expired_token_message(service_name, path, "non-interactive environment without valid token")
        )

    if not config.client_secret.exists():
        raise FileNotFoundError(
            f"Put your Google OAuth desktop client JSON at {config.client_secret}"
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(config.client_secret), scopes)
    creds = flow.run_local_server(port=0, prompt="consent")
    path.write_text(creds.to_json(), encoding="utf-8")
    return creds


def validate_credentials(config: Config) -> list[str]:
    """Validate and refresh enabled Google OAuth tokens before starting downloads."""
    services: list[str] = []
    if config.post_to_drive:
        services.append("drive")
    if config.post_to_youtube:
        services.append("youtube")
    errors: list[str] = []
    for name in services:
        try:
            connect(config, name)
        except Exception as exc:
            errors.append(str(exc))
    return errors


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
