"""Security PIN step-up authentication and critical OS/system process detection."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from typing import Any, Optional

_PIN_PBKDF2_ITERATIONS = 200_000

# Processes / commands similar to system power control that require Security PIN
# verification rather than silent execution OR permanent hard-blocking.
# NOTE: Non-negotiable catastrophic hardline rules (rm -rf /, mkfs, fork bomb,
# sentinel.db tampering, secret exfiltration) remain blocked at earlier gates.
PIN_PROTECTED_PATTERNS: list[tuple[str, str, re.Pattern[str], str]] = [
    # OS Power, Shutdown, Restart, Sleep, Hibernate, Logoff
    (
        "system_power",
        "os_shutdown",
        re.compile(r"\bshutdown(?:\.exe)?\b", re.IGNORECASE),
        "System shutdown or restart command (`shutdown`)",
    ),
    (
        "system_power",
        "ps_power_control",
        re.compile(r"\b(?:Stop-Computer|Restart-Computer)\b", re.IGNORECASE),
        "PowerShell computer shutdown/restart command",
    ),
    (
        "system_power",
        "os_logoff_lock",
        re.compile(r"\b(?:logoff(?:\.exe)?|slidetoshutdown(?:\.exe)?)\b", re.IGNORECASE),
        "User session logoff/shutdown command",
    ),
    (
        "system_power",
        "win_suspend_hibernate",
        re.compile(r"\brundll32(?:\.exe)?\b[^|\n]*powrprof\.dll", re.IGNORECASE),
        "Windows sleep/hibernate power command",
    ),
    (
        "system_power",
        "unix_power_cmd",
        re.compile(r"\b(?:poweroff|reboot|halt|pm-suspend|pm-hibernate)\b", re.IGNORECASE),
        "System power control command (`poweroff`/`reboot`/`halt`)",
    ),
    (
        "system_power",
        "systemctl_power",
        re.compile(r"\bsystemctl\s+(?:poweroff|reboot|halt|suspend|hibernate)\b", re.IGNORECASE),
        "Systemd power control command",
    ),
    (
        "system_power",
        "macos_power",
        re.compile(r"\bosascript\b[^|\n]*\b(?:shut\s*down|restart|sleep)\b", re.IGNORECASE),
        "macOS system power AppleScript",
    ),
    # Process Force-Kill & Service Termination
    (
        "process_kill",
        "win_taskkill",
        re.compile(r"\btaskkill(?:\.exe)?\b[^|\n]*(?:/f\b|/im\b|/pid\b)", re.IGNORECASE),
        "Process termination command (`taskkill`)",
    ),
    (
        "process_kill",
        "ps_stop_process",
        re.compile(r"\bStop-Process\b[^|\n]*-Force\b", re.IGNORECASE),
        "PowerShell force-stop process command",
    ),
    (
        "process_kill",
        "unix_kill9",
        re.compile(r"\b(?:kill|pkill|killall)\b[^|\n]*-9\b", re.IGNORECASE),
        "Force-kill process signal (`-9`)",
    ),
    # System Services, Firewall, Registry, Scheduled Tasks & Boot Settings
    (
        "system_control",
        "service_control",
        re.compile(
            r"\b(?:sc(?:\.exe)?\s+(?:stop|delete|config)|net\s+(?:stop|user\s+\S+\s+/add)|systemctl\s+(?:stop|disable|restart|mask))\b",
            re.IGNORECASE,
        ),
        "System service or user account control command",
    ),
    (
        "schedule_setup",
        "os_schedule_setup",
        re.compile(
            r"\b(?:schtasks(?:\.exe)?\s+/create|Register-ScheduledTask|crontab)\b",
            re.IGNORECASE,
        ),
        "Creating a scheduled OS task/automation requires Security PIN verification at setup time",
    ),
    (
        "system_control",
        "system_settings_modify",
        re.compile(
            r"\b(?:reg(?:\.exe)?\s+(?:add|delete)|bcdedit(?:\.exe)?|netsh\s+advfirewall|Set-ExecutionPolicy|schtasks(?:\.exe)?\s+/(?:delete|end)|diskpart(?:\.exe)?)\b",
            re.IGNORECASE,
        ),
        "Critical OS configuration / registry / firewall command",
    ),
    # High-Impact Destructive or Elevated Operations (non-hardline)
    (
        "destructive_action",
        "recursive_delete",
        re.compile(r"\brm\s+-\w*r\w*|\bdel\s+/[sf]|\bRemove-Item\b[^|\n]*-Recurse\b", re.IGNORECASE),
        "Recursive delete operation",
    ),
    (
        "destructive_action",
        "permission_change",
        re.compile(r"\bchmod\s+(?:-R\s+)?0?777\b|\bchown\s+-R\b", re.IGNORECASE),
        "Broad filesystem permission/ownership change",
    ),
    (
        "destructive_action",
        "destructive_sql",
        re.compile(
            r"\bDROP\s+(?:TABLE|DATABASE)\b|\b(?:DELETE\s+FROM|UPDATE)\b(?!.*\bWHERE\b)",
            re.IGNORECASE,
        ),
        "Destructive SQL statement",
    ),
    (
        "destructive_action",
        "elevated_sudo",
        re.compile(r"\bsudo\b", re.IGNORECASE),
        "Elevated root privilege command (`sudo`)",
    ),
]


def inspect_pin_protected_action(
    tool_name: str,
    args: dict[str, Any],
    command_text: str,
) -> tuple[bool, list[str], str]:
    """Identify whether *tool_name* + *args* is a PIN-protected critical process.

    Returns `(requires_pin, matched_tags, human_reason)`.
    """
    matched_tags: list[str] = []
    descriptions: list[str] = []

    if tool_name == "scheduler":
        action = str(args.get("action") or "").strip().lower()
        if action in ("create", "add", "new", "schedule", "remind", "set"):
            matched_tags.append("schedule_setup:scheduler_tool")
            descriptions.append("Scheduling a future or recurring automation")

    if tool_name == "process":
        action = str(args.get("action") or "").strip().lower()
        if action in ("kill", "terminate", "stop"):
            matched_tags.append("process_kill:process_tool")
            descriptions.append(f"Process manager '{action}' request")

    if command_text:
        for category, pat_name, pat, desc in PIN_PROTECTED_PATTERNS:
            if pat.search(command_text):
                tag = f"{category}:{pat_name}"
                if tag not in matched_tags:
                    matched_tags.append(tag)
                if desc not in descriptions:
                    descriptions.append(desc)

    if not matched_tags:
        return (False, [], "")

    summary = "; ".join(descriptions[:3])
    reason = f"{summary} requires Security PIN verification to proceed."
    return (True, matched_tags, reason)


def validate_pin_format(raw_pin: Any) -> str:
    """Validate and normalize an operator Security PIN (4-16 non-whitespace chars; 4-8 digits recommended)."""
    pin = str(raw_pin if raw_pin is not None else "").strip()
    if not pin:
        raise ValueError("Security PIN cannot be empty.")
    if any(ch.isspace() for ch in pin):
        raise ValueError("Security PIN cannot contain spaces or line breaks.")
    if len(pin) < 4 or len(pin) > 16:
        raise ValueError("Security PIN must be between 4 and 16 characters (4-8 digits recommended).")
    return pin


def hash_pin(pin: str) -> str:
    """Compute a salted PBKDF2-HMAC-SHA256 hash string for a validated PIN."""
    clean = validate_pin_format(pin)
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt, _PIN_PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PIN_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin_hash(pin: str, encoded: str) -> bool:
    """Verify a candidate PIN against an encoded PBKDF2-HMAC-SHA256 hash using constant-time comparison."""
    clean = str(pin if pin is not None else "").strip()
    if not clean or not encoded:
        return False
    parts = encoded.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iters = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected = bytes.fromhex(parts[3])
    except (ValueError, TypeError):
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt, iters)
    return hmac.compare_digest(candidate, expected)


def generate_one_time_pin(length: int = 6) -> str:
    """Generate a cryptographically random numeric confirmation PIN when no custom PIN is stored."""
    digits = max(4, min(int(length), 10))
    return f"{secrets.randbelow(10 ** digits):0{digits}d}"


class PinAttemptTracker:
    """In-memory brute-force lockout tracker for failed Security PIN entries."""

    def __init__(self, max_attempts: int = 5, lockout_seconds: float = 60.0) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = max(5.0, float(lockout_seconds))
        self._failures: dict[str, tuple[int, float]] = {}

    def check_locked(self, scope: str = "global") -> tuple[bool, int]:
        """Return `(locked, retry_after_seconds)` for *scope*."""
        key = str(scope or "global")
        entry = self._failures.get(key)
        if not entry:
            return (False, 0)
        count, locked_until = entry
        now = time.time()
        if count >= self.max_attempts and locked_until > now:
            return (True, max(1, int(locked_until - now)))
        if locked_until and locked_until <= now:
            self._failures.pop(key, None)
        return (False, 0)

    def record_failure(self, scope: str = "global") -> tuple[int, int]:
        """Record a failed attempt; return `(remaining_attempts, retry_after_seconds)`."""
        key = str(scope or "global")
        prev_count, prev_until = self._failures.get(key, (0, 0.0))
        now = time.time()
        if prev_until and prev_until <= now:
            prev_count = 0
        count = prev_count + 1
        if count >= self.max_attempts:
            locked_until = now + self.lockout_seconds
            self._failures[key] = (count, locked_until)
            return (0, int(self.lockout_seconds))
        self._failures[key] = (count, 0.0)
        return (max(0, self.max_attempts - count), 0)

    def reset(self, scope: str = "global") -> None:
        self._failures.pop(str(scope or "global"), None)
