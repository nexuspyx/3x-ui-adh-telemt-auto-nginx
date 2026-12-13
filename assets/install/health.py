"""Итоговая проверка без вывода адресов и содержимого ответов. Generated: 18:41.13.12.2026"""
import ipaddress
import json
import subprocess
import sys
import time
from pathlib import Path


SERVICES = ("nginx", "x-ui", "AdGuardHome", "telemt", "telemt-panel", "server-manager")


def run(*args, data=None):
    return subprocess.run(args, input=data, text=True, capture_output=True,
                          timeout=8, check=True).stdout.strip()


def snapshot(binary):
    states = {}
    for unit in SERVICES:
        try:
            raw = run("systemctl", "show", unit, "-p", "ActiveState", "-p", "MainPID",
                      "-p", "NRestarts", "-p", "InvocationID")
            info = dict(line.split("=", 1) for line in raw.splitlines())
            if info["ActiveState"] != "active" or int(info["MainPID"]) <= 0:
                raise RuntimeError(f"{unit}: служба не работает")
            if int(info["NRestarts"]) != 0:
                raise RuntimeError(f"{unit}: обнаружен автоматический перезапуск")
            states[unit] = (info["MainPID"], info["InvocationID"])
        except (KeyError, ValueError, subprocess.SubprocessError) as error:
            raise RuntimeError(f"{unit}: не удалось получить состояние") from error

    children = Path("/proc") / states["x-ui"][0] / "task"
    # Go может создавать дочерний процесс из любого потока.
    for entry in children.glob("*/children"):
        try:
            for pid in entry.read_text().split():
                if (Path("/proc") / pid / "exe").resolve() == Path(binary).resolve():
                    states["Xray"] = pid
                    return states
        except FileNotFoundError:
            continue
    raise RuntimeError("Xray: нет дочернего процесса 3X-UI")


def stable(binary):
    initial = snapshot(binary)
    for _ in range(6):
        time.sleep(5)
        current = snapshot(binary)
        for name, state in initial.items():
            if current.get(name) != state:
                raise RuntimeError(f"{name}: процесс сменился за время проверки")
    return initial


def listener(port, pid):
    output = run("ss", "-H", "-lntp", "sport", "=", ":" + port)
    return any(f"pid={pid}," in line for line in output.splitlines())


def xray_config(binary, ws, resolver):
    config = json.loads(Path(binary).with_name("config.json").read_text())
    dns_config = config.get("dns", {})
    if dns_config.get("queryStrategy") != "UseIPv4":
        return False
    servers = dns_config.get("servers", [])
    if not any(isinstance(s, dict) and s.get("address") == "127.0.0.1"
               and str(s.get("port")) == resolver and s.get("queryStrategy") == "UseIPv4"
               for s in servers):
        return False
    for inbound in config.get("inbounds", []):
        if str(inbound.get("port")) == ws:
            stream = inbound.get("streamSettings") or {}
            options = stream.get("sockopt") or {}
            return (inbound.get("listen") == "127.0.0.1" and stream.get("network") == "ws"
                    and options.get("trustedXForwardedFor") == ["X-Forwarded-For"])
    return False


def https(domain, port, path="/", codes=("200",)):
    # Закрытый путь панели передаём через stdin, не в аргументах процесса.
    if not path.startswith("/") or any(ch in path for ch in '\r\n"\\'):
        return False
    status = run("curl", "-q", "--noproxy", "*", "--silent", "--max-time", "5",
                 "--resolve", f"{domain}:{port}:127.0.0.1", "--output", "/dev/null",
                 "--write-out", "%{http_code}", "--config", "-",
                 data=f'url = "https://{domain}:{port}{path}"\n')
    return status in codes


def dns(port):
    for name in ("example.com", "telegram.org"):
        answers = run("dig", "+short", "+tries=1", "+time=2", "@127.0.0.1", "-p", port, name, "A")
        for value in answers.splitlines():
            try:
                if ipaddress.IPv4Address(value).is_global:
                    return True
            except ValueError:
                continue
    return False


def main(domain, panel, manager, web, internal, telemt, resolver, ws, trojan, grpc, binary):
    path = sys.stdin.readline().rstrip("\n")
    try:
        states = stable(binary)
    except RuntimeError as error:
        print(f"[Ошибка] {error}")
        return 1
    print("[OK] Службы и Xray стабильны 30 секунд")
    pid = states["Xray"]
    checks = [
        ("Nginx: конфигурация", lambda: run("nginx", "-t") is not None),
        ("Nginx: HTTPS и сертификат", lambda: https(domain, "443")),
        ("3X-UI: HTTPS", lambda: https(domain, panel, path, ("200", "302", "303", "307", "308"))),
        ("Xray: DNS и доверенный заголовок WS", lambda: xray_config(binary, ws, resolver)),
        ("Xray: TCP-входы", lambda: all(listener(p, pid) for p in ("8443", ws, trojan, grpc))),
        ("Xray: XHTTP", lambda: any("/dev/shm/uds2023.sock" in line and f"pid={pid}," in line
                                    for line in run("ss", "-H", "-xlpn").splitlines())),
        ("AdGuard Home: DNS", lambda: dns(resolver)),
        ("TeleMT: WEB", lambda: listener(telemt, states["telemt"][0])),
        ("TeleMT Panel: внутренний порт", lambda: listener(internal, states["telemt-panel"][0])),
        ("TeleMT Panel: HTTPS", lambda: https(domain, web)),
        ("Server Manager: HTTPS", lambda: https(domain, manager, codes=("200", "302", "303", "307", "308"))),
    ]
    failed = False
    for name, check in checks:
        try:
            ok = check()
        except (OSError, subprocess.SubprocessError, ValueError):
            ok = False
        print("[OK]" if ok else "[Ошибка]", name)
        failed |= not ok
    if snapshot(binary) != states:
        raise RuntimeError("Во время сетевых проверок изменились процессы служб")
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except RuntimeError as error:
        sys.exit(f"[Ошибка] {error}")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        sys.exit("[Ошибка] Не удалось выполнить итоговую проверку служб")
