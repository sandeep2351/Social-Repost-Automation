# Social Video Repost Automation

Daily automation that:
1. Reads your list of public YouTube channels and public Instagram accounts from `channels.json`.
2. Picks a platform using your 20-video priority ratio (**14 YouTube / 6 Instagram** in `platform_weights`) and randomly picks an enabled channel and an unposted video.
3. Checks whether the picked video belongs to a multi-part series (`Part 1`, `Part 2`, etc.); if so, downloads all unposted parts in order and uploads every part back-to-back as separate videos in the same run (`combine_parts: false`).
4. Downloads the video via `yt-dlp` + `ffmpeg` (or SocialCrawl for Instagram).
5. Uses Amazon Bedrock to generate a YouTube title, description (with source channel credit), tags, and a punchy thumbnail headline.
6. Extracts a crisp frame from the video and renders a `1280x720` thumbnail (supports both landscape 16:9 and vertical 9:16 Reels/Shorts).
7. Burns a clean frosted-glass channel watermark (`Chinni Kathalu 3D` in the top-left below player controls by default) onto every video.
8. Uploads both the video and thumbnail to Google Drive, uploads the video + thumbnail to your YouTube channel, and records all video/part IDs in `state/posted_history.json` so nothing is duplicated.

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

Run a real upload manually (defaults to `YOUTUBE_PRIVACY=public`, and automatically cross-posts to Instagram Reels if `IG_USER_ID` + `IG_ACCESS_TOKEN` are set):

```bash
.venv/bin/python -m curator.run
```

Backfill existing Shorts from your YouTube channel to Instagram Reels one by one (with the same description, tags, thumbnail, and YouTube links):

```bash
.venv/bin/python -m curator.youtube_to_instagram --dry-run --limit 3
.venv/bin/python -m curator.youtube_to_instagram --limit 5
```

## 3. GitHub Actions Daily Schedule

Push this project to a GitHub repository. The workflow `.github/workflows/daily-repost.yml` is triggered via `workflow_dispatch` (by your `cron-job.org` schedule at **10:00 AM IST** and **6:00 PM IST**, or manually via **Run workflow**).

> **Important for YouTube downloads on GitHub Actions**: GitHub's cloud runner IPs trigger YouTube's *"Sign in to confirm you're not a bot"* check unless `YT_COOKIES_TXT` is set. Export YouTube cookies from Chrome on your Mac and upload them to GitHub Secrets:
> ```bash
> .venv/bin/yt-dlp --cookies-from-browser chrome --cookies /tmp/yt_cookies.txt --skip-download "https://www.youtube.com/watch?v=rRiikBLSXY8" && gh secret set YT_COOKIES_TXT < /tmp/yt_cookies.txt && rm -f /tmp/yt_cookies.txt
> ```
> Alternatively, install the macOS local schedule (`10:00 AM` & `6:00 PM` when your Mac is awake) which downloads YouTube without cookies:
> ```bash
> .venv/bin/python -m curator.run --schedule
> ```

Add these repository **Secrets** in GitHub (**Settings → Secrets and variables → Actions**), or run `./scripts/sync_github_secrets.sh` inside your pushed repo to copy them directly from `../youtube-agent-skill/automation`:

| Secret | Required | Notes |
| --- | --- | --- |
| `GOOGLE_CLIENT_SECRET_JSON` | Yes | Full contents of `client_secret.json` (same as `youtube-agent-skill`) |
| `YOUTUBE_TOKEN_JSON` | Yes | Full contents of `youtube_token.json` |
| `DRIVE_TOKEN_JSON` | Yes | Full contents of `drive_token.json` |
| `AWS_BEARER_TOKEN_BEDROCK` | Recommended | Enables AI titles, descriptions, tags, and thumbnail headlines |
| `DRIVE_FOLDER_ID` | Optional | Target Google Drive folder ID (auto-creates `Curated Reposts` if omitted) |
| `YOUTUBE_PRIVACY` | Optional | `public` (default), `private`, or `unlisted` |
| `SOCIALCRAWL_API_KEY` | Recommended | SocialCrawl `sc_...` key to fetch public Instagram Reels without cookies |
| `IG_COOKIES_TXT` | Optional | Netscape `cookies.txt` for Instagram (only needed if not using `SOCIALCRAWL_API_KEY`) |
| `YT_COOKIES_TXT` | Recommended | Netscape `cookies.txt` for YouTube exported from an Incognito/dedicated session |
| `YT_PROXY` | Optional | HTTP/SOCKS5 proxy URL (`http://...` or `socks5://...`) for `yt-dlp` on GitHub runners |
| `WG_CONFIGS` | Optional | Multiple WireGuard `.conf` profiles (JSON or `---`-separated) for automatic VPN IP rotation when YouTube blocks an IP |
| `IG_USER_ID` | Optional | Numeric Instagram Professional account ID for automated Reels publishing |
| `IG_ACCESS_TOKEN` | Optional | Meta Graph API token (`instagram_basic`, `instagram_content_publish`) |
| `POST_TO_INSTAGRAM` | Optional | `yes`/`no` (auto-enabled when `IG_USER_ID` and `IG_ACCESS_TOKEN` are set) |
| `IG_SHARE_TO_FEED` | Optional | `yes` (default) or `no` to share Reels to the main profile grid |
| `IG_YOUTUBE_CHANNEL_URL` | Optional | YouTube channel URL appended to Instagram Reel captions |
