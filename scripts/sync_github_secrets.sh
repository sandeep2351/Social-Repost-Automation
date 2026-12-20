#!/usr/bin/env bash
set -euo pipefail

# Sync existing secrets from ../youtube-agent-skill/automation into the current
# GitHub repository's Actions secrets using gh CLI (never prints secret values).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SHARED_DIR="${SHARED_AUTOMATION_DIR:-${PROJECT_DIR}/../youtube-agent-skill/automation}"
SECRETS_DIR="${SHARED_DIR}/secrets"
SHARED_ENV="${SHARED_DIR}/.env"

for file in client_secret.json youtube_token.json drive_token.json; do
  if [[ ! -f "${SECRETS_DIR}/${file}" ]]; then
    echo "Missing ${SECRETS_DIR}/${file}" >&2
    exit 1
  fi
done

if [[ ! -f "${SHARED_ENV}" ]]; then
  echo "Missing ${SHARED_ENV}" >&2
  exit 1
fi

gh secret set GOOGLE_CLIENT_SECRET_JSON < "${SECRETS_DIR}/client_secret.json"
gh secret set YOUTUBE_TOKEN_JSON < "${SECRETS_DIR}/youtube_token.json"
gh secret set DRIVE_TOKEN_JSON < "${SECRETS_DIR}/drive_token.json"

python3 - "${SHARED_ENV}" "${PROJECT_DIR}/.env" << 'PY'
import subprocess
import sys
from pathlib import Path

for path in sys.argv[1:]:
    env_file = Path(path)
    if not env_file.exists():
        continue
    vals = {}
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        k, v = line.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")

    for key in (
        "AWS_BEARER_TOKEN_BEDROCK",
        "DRIVE_FOLDER_ID",
        "YOUTUBE_PRIVACY",
        "SOCIALCRAWL_API_KEY",
        "WATERMARK_GATEWAY_URL",
        "GATEWAY_API_KEY",
        "CLEANVID_API_KEY",
        "CLEANVID_BASE_URL",
        "DEWATERMARK_API_KEY",
        "ERASEWATERMARK_API_KEY",
        "PIXMIND_API_KEY",
        "PIXMIND_ENGINE",
        "PIXMIND_DEFAULT_REGIONS",
        "PUBLIC_BASE_URL",
        "IG_USER_ID",
        "IG_ACCESS_TOKEN",
        "POST_TO_INSTAGRAM",
        "IG_SHARE_TO_FEED",
        "IG_YOUTUBE_CHANNEL_URL",
    ):
        val = vals.get(key, "").strip()
        if val:
            subprocess.run(["gh", "secret", "set", key], input=val, text=True, check=True)
            print(f"Synced GitHub secret: {key}")
PY

echo "Synced Google and Bedrock secrets from ${SHARED_DIR} to GitHub repository secrets."
