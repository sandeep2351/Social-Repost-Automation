# Social Video Repost Automation

Daily automation that:
1. Reads your list of public YouTube channels and public Instagram accounts from `channels.json`.
2. Randomly picks an enabled channel and selects a random recent unposted video (any length).
3. Downloads the video via `yt-dlp` + `ffmpeg`.
4. Uses Amazon Bedrock to generate a YouTube title, description (with source channel credit), tags, and a punchy thumbnail headline.
5. Extracts a crisp frame from the video and renders a `1280x720` thumbnail (supports both landscape 16:9 and vertical 9:16 Reels/Shorts).
6. Uploads both the video and thumbnail to Google Drive, uploads the video + thumbnail to your YouTube channel, and records the video ID in `state/posted_history.json` so it is never duplicated.

## 1. Configure Channels

Edit `channels.json` and add your public YouTube and Instagram channels with `"enabled": true`:

```json
{
  "selection": {
    "recent_pool_size": 15,
    "max_duration_seconds": 0,
    "retry_other_channels_on_failure": true
  },
  "channels": [
    {
      "name": "Channel One",
      "platform": "youtube",
      "url": "https://www.youtube.com/@handle",
      "niche": "tech",
      "enabled": true
    },
    {
      "name": "Creator Two",
      "platform": "instagram",
      "url": "https://www.instagram.com/username/",
      "niche": "fitness",
      "enabled": true
    }
  ]
}
```

## 2. Local Setup & Verification

```bash
cd /Users/sandeepsmac/Documents/automations/social-repost-automation
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Locally, `curator/config.py` automatically falls back to `../youtube-agent-skill/automation/.env` and `../youtube-agent-skill/automation/secrets/` if your local `.env` or `secrets/` files are not filled in yet.

Verify configuration and test without uploading:

```bash
.venv/bin/python -m curator.run --check
.venv/bin/python -m curator.run --dry-run
```

Run a real upload manually (defaults to `YOUTUBE_PRIVACY=private` until you change it):

```bash
.venv/bin/python -m curator.run
```

## 3. GitHub Actions Daily Schedule

Push this project to a GitHub repository. The workflow `.github/workflows/daily-repost.yml` runs twice every day at **10:00 AM IST (`30 4 * * *` UTC)** and **6:00 PM IST (`30 12 * * *` UTC)** and also supports manual runs via **Run workflow**.

Add these repository **Secrets** in GitHub (**Settings → Secrets and variables → Actions**), or run `./scripts/sync_github_secrets.sh` inside your pushed repo to copy them directly from `../youtube-agent-skill/automation`:

| Secret | Required | Notes |
| --- | --- | --- |
| `GOOGLE_CLIENT_SECRET_JSON` | Yes | Full contents of `client_secret.json` (same as `youtube-agent-skill`) |
| `YOUTUBE_TOKEN_JSON` | Yes | Full contents of `youtube_token.json` |
| `DRIVE_TOKEN_JSON` | Yes | Full contents of `drive_token.json` |
| `AWS_BEARER_TOKEN_BEDROCK` | Recommended | Enables AI titles, descriptions, tags, and thumbnail headlines |
| `DRIVE_FOLDER_ID` | Optional | Target Google Drive folder ID (auto-creates `Curated Reposts` if omitted) |
| `YOUTUBE_PRIVACY` | Optional | `private` (default), `unlisted`, or `public` |
| `SOCIALCRAWL_API_KEY` | Recommended | SocialCrawl `sc_...` key to fetch public Instagram Reels without cookies |
| `IG_COOKIES_TXT` | Optional | Netscape `cookies.txt` for Instagram (only needed if not using `SOCIALCRAWL_API_KEY`) |
| `YT_COOKIES_TXT` | Optional | Netscape `cookies.txt` for YouTube if GitHub runner IPs hit bot checks |
