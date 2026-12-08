"""WireGuard VPN manager that rotates across multiple .conf profiles when an IP is blocked."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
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


def _ipv6_disabled() -> bool:
    flag = Path("/proc/sys/net/ipv6/conf/all/disable_ipv6")
    if not flag.exists():
        return False
    try:
        if flag.read_text(encoding="utf-8").strip() == "1":
            return True
    except OSError:
        return False
    # Also treat hosts with no global IPv6 route (like GitHub Actions Azure VMs) as IPv4-only.
    routes = Path("/proc/net/ipv6_route")
    if routes.exists():
        try:
            for line in routes.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                # Default IPv6 route (dest=0000... prefix=00) on a non-lo interface
                if len(parts) >= 10 and parts[0] == "0" * 32 and parts[1] == "00" and parts[9] != "lo":
                    return False
            return True
        except OSError:
            pass
    return False


def prepare_wg_conf(
    raw_text: str,
    *,
    has_resolvconf: bool,
    ipv4_only: bool = False,
) -> tuple[str, list[str]]:
    """Normalize a WireGuard .conf and strip DNS lines (and IPv6 if disabled) when needed."""
    dns_ips: list[str] = []
    out_lines: list[str] = []
    for raw_line in raw_text.replace("\r\n", "\n").splitlines():
        dns_match = re.match(r"^\s*DNS\s*=\s*(.+)$", raw_line, flags=re.IGNORECASE)
        if dns_match:
            for token in dns_match.group(1).split(","):
                ip = token.strip()
                if ip and (not ipv4_only or ":" not in ip):
                    dns_ips.append(ip)
            if not has_resolvconf:
                continue
        if ipv4_only:
            kv_match = re.match(r"^\s*(Address|AllowedIPs)\s*=\s*(.+)$", raw_line, flags=re.IGNORECASE)
            if kv_match:
                key_name = kv_match.group(1)
                v4_vals = [v.strip() for v in kv_match.group(2).split(",") if v.strip() and ":" not in v]
                if v4_vals:
                    out_lines.append(f"{key_name} = {', '.join(v4_vals)}")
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
        self._saved_resolv_conf: str | None = None
        self._disabled_uplink_dns: str = ""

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

    def _run_wg_quick(self, action: str, target: str) -> subprocess.CompletedProcess[str]:
        cmd = [*self._cmd_prefix(), "wg-quick", action, target]
        return subprocess.run(cmd, capture_output=True, text=True, check=False)

    def _default_uplink_interface(self) -> str:
        if not shutil.which("ip"):
            return ""
        proc = subprocess.run(
            ["ip", "-4", "route", "show", "default"],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in proc.stdout.splitlines():
            parts = line.split()
            if "dev" in parts:
                idx = parts.index("dev")
                if idx + 1 < len(parts):
                    iface = parts[idx + 1].strip()
                    if iface and iface != self._interface:
                        return iface
        return ""

    def _apply_systemd_dns(self, dns_ips: list[str]) -> None:
        merged_dns: list[str] = []
        for ip in [*dns_ips, "1.1.1.1", "8.8.8.8"]:
            if ip and ip not in merged_dns:
                merged_dns.append(ip)
        prefix = self._cmd_prefix()
        if shutil.which("resolvectl"):
            r1 = subprocess.run(
                [*prefix, "resolvectl", "dns", self._interface, *merged_dns],
                capture_output=True,
                text=True,
                check=False,
            )
            r2 = subprocess.run(
                [*prefix, "resolvectl", "domain", self._interface, "~."],
                capture_output=True,
                text=True,
                check=False,
            )
            uplink = self._default_uplink_interface()
            if uplink:
                r3 = subprocess.run(
                    [*prefix, "resolvectl", "default-route", uplink, "false"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if r3.returncode == 0:
                    self._disabled_uplink_dns = uplink
            subprocess.run(
                [*prefix, "resolvectl", "flush-caches"],
                capture_output=True,
                text=True,
                check=False,
            )
            if r1.returncode == 0 and r2.returncode == 0:
                return
            print(f"Warning: resolvectl failed ({r1.stderr.strip()} {r2.stderr.strip()})")
        resolv_conf = Path("/etc/resolv.conf")
        if resolv_conf.exists() and not resolv_conf.is_symlink():
            try:
                self._saved_resolv_conf = resolv_conf.read_text(encoding="utf-8")
            except OSError:
                self._saved_resolv_conf = None
            content = "".join(f"nameserver {ip}\n" for ip in merged_dns)
            subprocess.run(
                [*prefix, "tee", "/etc/resolv.conf"],
                input=content,
                capture_output=True,
                text=True,
                check=False,
            )

    def _stage_conf(self, prepared_text: str) -> str:
        """Write config to /etc/wireguard/<iface>.conf as root (0600) when possible."""
        prefix = self._cmd_prefix()
        etc_conf = Path(f"/etc/wireguard/{self._interface}.conf")
        if not prefix or subprocess.run([*prefix, "true"], capture_output=True, check=False).returncode == 0:
            subprocess.run([*prefix, "mkdir", "-p", "/etc/wireguard"], capture_output=True, check=False)
            subprocess.run([*prefix, "chmod", "700", "/etc/wireguard"], capture_output=True, check=False)
            write_proc = subprocess.run(
                [*prefix, "tee", str(etc_conf)],
                input=prepared_text,
                capture_output=True,
                text=True,
                check=False,
            )
            if write_proc.returncode == 0:
                subprocess.run([*prefix, "chmod", "600", str(etc_conf)], capture_output=True, check=False)
                self._active_conf_path = etc_conf
                return str(etc_conf)

        self._temp_dir = tempfile.TemporaryDirectory(prefix="wg_curator_")
        Path(self._temp_dir.name).chmod(0o700)
        conf_path = Path(self._temp_dir.name) / f"{self._interface}.conf"
        conf_path.write_text(prepared_text, encoding="utf-8")
        conf_path.chmod(0o600)
        self._active_conf_path = conf_path
        return str(conf_path)

    def _check_connectivity(self) -> bool:
        req = urllib.request.Request(
            self._connectivity_url,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        last_exc: Exception | None = None
        for attempt in range(3):
            if attempt > 0:
                time.sleep(1.5)
            try:
                with urllib.request.urlopen(req, timeout=8) as resp:
                    if 200 <= resp.status < 400:
                        return True
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
                last_exc = exc

        wg_stat = subprocess.run(
            [*self._cmd_prefix(), "wg", "show", self._interface],
            capture_output=True,
            text=True,
            check=False,
        )
        detail = wg_stat.stdout.strip().replace("\n", " | ") if wg_stat.returncode == 0 else wg_stat.stderr.strip()
        print(f"WireGuard connectivity check failed ({last_exc}); wg status: {detail}")
        return False

    def disconnect(self) -> None:
        """Tear down the active WireGuard interface if one is up."""
        if self._disabled_uplink_dns and shutil.which("resolvectl"):
            prefix = self._cmd_prefix()
            subprocess.run(
                [*prefix, "resolvectl", "default-route", self._disabled_uplink_dns, "true"],
                capture_output=True,
                text=True,
                check=False,
            )
            subprocess.run(
                [*prefix, "resolvectl", "flush-caches"],
                capture_output=True,
                text=True,
                check=False,
            )
            self._disabled_uplink_dns = ""
        if self._active_conf_path:
            target = str(self._active_conf_path)
            proc = self._run_wg_quick("down", target)
            if proc.returncode == 0:
                print(f"Disconnected WireGuard VPN ({self._active_name}).")
            else:
                print(f"Warning: wg-quick down failed for {self._active_name}: {proc.stderr.strip()}")
            if str(self._active_conf_path).startswith("/etc/wireguard/"):
                subprocess.run(
                    [*self._cmd_prefix(), "rm", "-f", str(self._active_conf_path)],
                    capture_output=True,
                    check=False,
                )
        if self._saved_resolv_conf is not None:
            subprocess.run(
                [*self._cmd_prefix(), "tee", "/etc/resolv.conf"],
                input=self._saved_resolv_conf,
                capture_output=True,
                text=True,
                check=False,
            )
            self._saved_resolv_conf = None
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
        has_resolvconf = shutil.which("resolvconf") is not None
        prepared_text, dns_ips = prepare_wg_conf(
            cfg.text,
            has_resolvconf=has_resolvconf,
            ipv4_only=_ipv6_disabled(),
        )
        target = self._stage_conf(prepared_text)

        proc = self._run_wg_quick("up", target)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            print(f"WireGuard profile '{cfg.name}' failed to start: {err}")
            if str(target).startswith("/etc/wireguard/"):
                subprocess.run(
                    [*self._cmd_prefix(), "rm", "-f", target],
                    capture_output=True,
                    check=False,
                )
            self._active_conf_path = None
            if self._temp_dir is not None:
                self._temp_dir.cleanup()
                self._temp_dir = None
            return False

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
