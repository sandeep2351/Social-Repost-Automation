"""WireGuard VPN manager that rotates across multiple .conf profiles when an IP is blocked."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request


@dataclass(frozen=True)
class WireGuardConfig:
    """Single WireGuard tunnel configuration."""

    name: str
    text: str


def _looks_like_wg_conf(text: str) -> bool:
    lowered = text.lower()
    return "[interface]" in lowered and "[peer]" in lowered


def parse_wg_configs(raw: str) -> list[WireGuardConfig]:
    """Parse WireGuard configs from JSON dict/list or '---'/'===' separated INI blocks."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return []

    if cleaned.startswith("{") or cleaned.startswith("["):
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            items: list[WireGuardConfig] = []
            for key, val in parsed.items():
                text = str(val or "").strip()
                if _looks_like_wg_conf(text):
                    items.append(WireGuardConfig(name=str(key).strip() or f"wg-{len(items)}", text=text))
            if items:
                return items
        elif isinstance(parsed, list):
            items = []
            for idx, val in enumerate(parsed):
                text = str(val or "").strip()
                if _looks_like_wg_conf(text):
                    items.append(WireGuardConfig(name=f"wg-{idx}", text=text))
            if items:
                return items

    blocks = re.split(r"(?m)^\s*(?:---+|\===+)\s*$", cleaned)
    configs: list[WireGuardConfig] = []
    for idx, block in enumerate(blocks):
        block = block.strip()
        if _looks_like_wg_conf(block):
            configs.append(WireGuardConfig(name=f"wg-{idx}", text=block))
    return configs


def load_wg_configs(
    *,
    raw_env: str = "",
    configs_file: Path | None = None,
    configs_dir: Path | None = None,
) -> list[WireGuardConfig]:
    """Load WireGuard configs from WG_CONFIGS env, bundle file, and/or wg_configs/*.conf."""
    configs: list[WireGuardConfig] = []
    seen_texts: set[str] = set()

    def _add(items: list[WireGuardConfig]) -> None:
        for item in items:
            normalized = item.text.replace("\r\n", "\n").strip()
            if normalized and normalized not in seen_texts:
                seen_texts.add(normalized)
                configs.append(WireGuardConfig(name=item.name, text=normalized))

    if raw_env.strip():
        _add(parse_wg_configs(raw_env))
    if configs_file and configs_file.exists():
        _add(parse_wg_configs(configs_file.read_text(encoding="utf-8")))
    if configs_dir and configs_dir.is_dir():
        for path in sorted(configs_dir.glob("*.conf")):
            text = path.read_text(encoding="utf-8").strip()
            if _looks_like_wg_conf(text):
                _add([WireGuardConfig(name=path.stem, text=text)])
    return configs


def prepare_wg_conf(raw_text: str, *, has_resolvconf: bool) -> tuple[str, list[str]]:
    """Normalize a WireGuard .conf and strip DNS lines when resolvconf is absent."""
    dns_ips: list[str] = []
    out_lines: list[str] = []
    for raw_line in raw_text.replace("\r\n", "\n").splitlines():
        match = re.match(r"^\s*DNS\s*=\s*(.+)$", raw_line, flags=re.IGNORECASE)
        if match:
            for token in match.group(1).split(","):
                ip = token.strip()
                if ip:
                    dns_ips.append(ip)
            if not has_resolvconf:
                continue
        out_lines.append(raw_line)
    return "\n".join(out_lines).rstrip() + "\n", dns_ips


class WireGuardRotator:
    """Manages rotating through multiple WireGuard VPN tunnels."""

    def __init__(
        self,
        configs: list[WireGuardConfig],
        *,
        interface_name: str = "wgcurator",
        connectivity_url: str = "https://www.youtube.com/generate_204",
    ) -> None:
        self._configs = list(configs)
        self._interface = re.sub(r"[^a-zA-Z0-9_=+.-]", "", interface_name)[:15] or "wgcurator"
        self._connectivity_url = connectivity_url
        self._next_index = 0
        self._active_conf_path: Path | None = None
        self._active_name: str = ""
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None

    @property
    def has_configs(self) -> bool:
        return bool(self._configs)

    @property
    def has_next(self) -> bool:
        return self._next_index < len(self._configs)

    @property
    def is_connected(self) -> bool:
        return self._active_conf_path is not None

    @property
    def current_name(self) -> str:
        return self._active_name

    def __enter__(self) -> "WireGuardRotator":
        return self

    def __exit__(self, *_exc) -> None:
        self.disconnect()

    def _cmd_prefix(self) -> list[str]:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            return []
        return ["sudo", "-n"]

    def _run_wg_quick(self, action: str, conf_path: Path) -> subprocess.CompletedProcess[str]:
        cmd = [*self._cmd_prefix(), "wg-quick", action, str(conf_path)]
        return subprocess.run(cmd, capture_output=True, text=True, check=False)

    def _apply_systemd_dns(self, dns_ips: list[str]) -> None:
        if not dns_ips or not shutil.which("resolvectl"):
            return
        cmd = [*self._cmd_prefix(), "resolvectl", "dns", self._interface, *dns_ips]
        subprocess.run(cmd, capture_output=True, text=True, check=False)

    def _check_connectivity(self) -> bool:
        req = urllib.request.Request(
            self._connectivity_url,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return 200 <= resp.status < 400
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            return False

    def disconnect(self) -> None:
        """Tear down the active WireGuard interface if one is up."""
        if self._active_conf_path and self._active_conf_path.exists():
            proc = self._run_wg_quick("down", self._active_conf_path)
            if proc.returncode == 0:
                print(f"Disconnected WireGuard VPN ({self._active_name}).")
            else:
                print(f"Warning: wg-quick down failed for {self._active_name}: {proc.stderr.strip()}")
        self._active_conf_path = None
        self._active_name = ""
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def _connect_config(self, cfg: WireGuardConfig) -> bool:
        if not shutil.which("wg-quick"):
            print("Warning: wg-quick is not installed; skipping WireGuard VPN.")
            return False

        self.disconnect()
        self._temp_dir = tempfile.TemporaryDirectory(prefix="wg_curator_")
        Path(self._temp_dir.name).chmod(0o700)
        conf_path = Path(self._temp_dir.name) / f"{self._interface}.conf"

        has_resolvconf = shutil.which("resolvconf") is not None
        prepared_text, dns_ips = prepare_wg_conf(cfg.text, has_resolvconf=has_resolvconf)
        conf_path.write_text(prepared_text, encoding="utf-8")
        conf_path.chmod(0o600)

        proc = self._run_wg_quick("up", conf_path)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            print(f"WireGuard profile '{cfg.name}' failed to start: {err}")
            self._temp_dir.cleanup()
            self._temp_dir = None
            return False

        self._active_conf_path = conf_path
        self._active_name = cfg.name
        if not has_resolvconf:
            self._apply_systemd_dns(dns_ips)

        if not self._check_connectivity():
            print(f"WireGuard profile '{cfg.name}' connected but YouTube connectivity check failed; trying next profile...")
            self.disconnect()
            return False

        print(f"Connected WireGuard VPN ({cfg.name}).")
        return True

    def ensure_connected(self) -> bool:
        """Connect to the first working WireGuard profile if not already connected."""
        if self.is_connected:
            return True
        return self.rotate()

    def rotate(self) -> bool:
        """Switch to the next available WireGuard profile; returns False when exhausted."""
        while self._next_index < len(self._configs):
            idx = self._next_index
            self._next_index += 1
            cfg = self._configs[idx]
            print(f"Switching WireGuard VPN to profile {idx + 1}/{len(self._configs)}: {cfg.name}")
            if self._connect_config(cfg):
                return True
        self.disconnect()
        return False
