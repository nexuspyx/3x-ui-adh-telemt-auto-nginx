"""Доступ к агрегатам только из авторизованной панели."""
import collections
import hashlib
import json
import sqlite3
import subprocess
import threading
import time
import zlib
from contextlib import closing
from pathlib import Path

ROOT = Path("/var/lib/server-manager/interests")
DB = ROOT / "interests.db"
UNIT = "sm-interests.service"
LOCK = threading.Lock()
LAST_CHANGE = -5


def system(*args):
    return subprocess.run(["systemctl", *args, UNIT], timeout=15, capture_output=True).returncode == 0


def decode(raw):
    stream = zlib.decompressobj()
    data = stream.decompress(raw, 8193)
    if len(data) > 8192 or not stream.eof or stream.unused_data:
        raise ValueError
    row = json.loads(data)
    if not isinstance(row, dict) or set(row) != {"Domains", "IPs", "Other", "Sites"}:
        raise ValueError
    if any(type(row[k]) is not int or row[k] < 0 for k in ("Domains", "IPs", "Other")):
        raise ValueError
    if not isinstance(row["Sites"], dict) or len(row["Sites"]) > 64:
        raise ValueError
    for item in row["Sites"].values():
        if not isinstance(item, dict) or type(item.get("N")) is not int or item["N"] < 1:
            raise ValueError
    return row


def report(client, days, source):
    if type(days) is not int or days not in (7, 30) or type(client) is not int or client < 0:
        raise ValueError
    with closing(sqlite3.connect(Path(source).as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        people = dict(db.execute("SELECT id,email FROM clients ORDER BY id"))
    result = dict(active=system("is-active"), enabled=system("is-enabled"),
                  installed=Path("/usr/local/bin/sm-interests").is_file(),
                  clients=list(people.items()), sites=[], domains=0, ips=0, other=0)
    if not client:
        return result
    if client not in people:
        raise ValueError
    key = hashlib.sha256(f"{client}:{people[client]}".encode()).hexdigest()
    counts = collections.Counter()
    groups = json.loads(Path("/etc/sm-interests/interests-catalog.json").read_text())
    allowed = {site: group for group, sites in groups.items() for site in sites}
    if DB.is_file():
        with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            for (raw,) in db.execute(
                "SELECT data FROM daily WHERE length(data)<=16384 AND client=? AND day BETWEEN date('now',?) AND date('now')",
                (key, f"-{days-1} days"),
            ):
                row = decode(raw)
                result["domains"] += row["Domains"]
                result["ips"] += row["IPs"]
                result["other"] += row["Other"]
                counts.update({name: item["N"] for name, item in row["Sites"].items() if name in allowed})
    result["sites"] = [(name, n, allowed[name]) for name, n in counts.most_common(30)]
    return result


def handle(handler, source):
    global LAST_CHANGE
    handler.close_connection = True
    if not handler.is_authenticated():
        return handler.send_json({}, 401)
    if handler.headers.get("X-Interests") != "1" or handler.headers.get("Sec-Fetch-Site") != "same-origin":
        return handler.send_json({}, 403)
    try:
        size = int(handler.headers.get("Content-Length", "0"))
        if not 0 < size <= 256 or handler.headers.get("Transfer-Encoding"):
            raise ValueError
        data = json.loads(handler.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError
        with LOCK:
            if set(data) == {"client", "days"}:
                result = report(data["client"], data["days"], source)
            else:
                if time.monotonic() - LAST_CHANGE < 5:
                    return handler.send_json({}, 429)
                LAST_CHANGE = time.monotonic()
                if set(data) == {"enabled"} and type(data["enabled"]) is bool:
                    enabled = data["enabled"]
                    if not system("enable" if enabled else "disable", "--now"):
                        raise RuntimeError
                    if system("is-active") != enabled:
                        raise RuntimeError
                elif data == {"reset": "СБРОСИТЬ"}:
                    if system("is-active") or system("is-enabled"):
                        raise ValueError
                    if DB.is_file():
                        with closing(sqlite3.connect(DB.as_uri()+"?mode=rw", uri=True)) as db:
                            db.execute("PRAGMA secure_delete=ON")
                            db.execute("DELETE FROM daily")
                            db.commit()
                else:
                    raise ValueError
                result = {"ok": True}
    except (ValueError, UnicodeError, OverflowError):
        return handler.send_json({}, 400)
    except Exception:
        return handler.send_json({}, 503)
    handler.send_json(result)
