# Сборка 13:59.13.12.2026
"""Совместное управление TeleMT и панелью через systemd."""
import subprocess
import threading
from pathlib import Path

UNITS = ("telemt.service", "telemt-panel.service")
LOCK = threading.RLock()
GUARDS = tuple(Path("/etc/systemd/system") / (unit + ".d") /
               "90-server-manager-disabled.conf" for unit in UNITS)


def systemctl(*args):
    return subprocess.run(["systemctl", *args], check=True, capture_output=True,
                          text=True, timeout=60).stdout.strip()


def state():
    with LOCK:
        try:
            values = [dict(line.split("=", 1) for line in systemctl(
                "show", "-p", "UnitFileState", "-p", "ActiveState", unit
            ).splitlines()) for unit in UNITS]
            guarded = [path.exists() for path in GUARDS]
            if all(guarded) and all(v["UnitFileState"] == "disabled" and
                                    v["ActiveState"] == "inactive" for v in values):
                return "off"
            if not any(guarded) and all(v["UnitFileState"] == "enabled" and
                                        v["ActiveState"] == "active" for v in values):
                return "on"
        except (OSError, subprocess.SubprocessError, KeyError, ValueError):
            return "unknown"
        return "partial"


def set_enabled(enabled):
    with LOCK:
        for path in GUARDS:
            # Пока файл существует, systemd пропускает даже явный restart.
            content = f"[Unit]\nConditionPathExists=!{path}\n"
            saved = path.with_suffix(".inactive")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.read_text() != content:
                raise ValueError("Unexpected systemd override")
            if enabled and path.exists():
                path.rename(saved)
            elif not enabled and not path.exists():
                if not saved.exists():
                    with saved.open("x") as stream:
                        stream.write(content)
                if saved.read_text() != content:
                    raise ValueError("Unexpected saved override")
                saved.rename(path)
        systemctl("daemon-reload")
        systemctl("enable" if enabled else "disable", "--now", *UNITS)
        if state() != ("on" if enabled else "off"):
            raise ValueError("Unexpected TeleMT state")


def restart_active():
    with LOCK:
        if not any(path.exists() for path in GUARDS):
            systemctl("try-restart", *UNITS)
