"""Install or remove a local macOS LaunchAgent that runs twice daily (10:00 AM & 6:00 PM)."""

from pathlib import Path
import plistlib
import subprocess

from .config import PROJECT_ROOT

LABEL = "com.sandeep.socialrepost"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG_DIR = PROJECT_ROOT / "logs"


def _python() -> str:
    venv_python = PROJECT_ROOT / ".venv" / "bin" / "python"
    if venv_python.exists():
        return str(venv_python)
    return "python3"


def install() -> None:
    """Install and load a LaunchAgent running at 10:00 and 18:00 local Mac time."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # Sync git history before/after so Mac and GitHub Actions never duplicate uploads.
    shell_cmd = (
        f"cd '{PROJECT_ROOT}' && "
        "(git pull --rebase origin main || true) && "
        f"'{_python()}' -m curator.run && "
        "git add state/posted_history.json && "
        "(git diff --cached --quiet || (git commit -m 'Record local curated repost' && git push origin main || true))"
    )
    payload = {
        "Label": LABEL,
        "ProgramArguments": ["/bin/zsh", "-lc", shell_cmd],
        "WorkingDirectory": str(PROJECT_ROOT),
        "StartCalendarInterval": [
            {"Hour": 10, "Minute": 0},
            {"Hour": 18, "Minute": 0},
        ],
        "StandardOutPath": str(LOG_DIR / "curator.log"),
        "StandardErrorPath": str(LOG_DIR / "curator.err"),
    }
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    PLIST_PATH.write_bytes(plistlib.dumps(payload))
    subprocess.run(["launchctl", "unload", str(PLIST_PATH)], check=False)
    subprocess.run(["launchctl", "load", str(PLIST_PATH)], check=True)
    print(f"Installed macOS schedule: {PLIST_PATH} (runs at 10:00 and 18:00 when Mac is awake).")


def remove() -> None:
    if PLIST_PATH.exists():
        subprocess.run(["launchctl", "unload", str(PLIST_PATH)], check=False)
        PLIST_PATH.unlink()
    print("Removed macOS schedule.")
