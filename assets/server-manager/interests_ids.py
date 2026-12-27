"""Минимальная карта идентификаторов в tmpfs для изолированного сборщика."""
import hashlib
import json
import os
import sqlite3
from pathlib import Path

os.umask(0o077)
path = Path("/run/sm-interests/clients.json")
with sqlite3.connect("file:/etc/x-ui/x-ui.db?mode=ro", uri=True, timeout=1) as db:
    rows = db.execute("SELECT id,email FROM clients LIMIT 1001").fetchall()
if len(rows) > 1000:
    raise RuntimeError("Превышен лимит клиентов")
mapping = {hashlib.sha256(email.encode()).hexdigest():
           hashlib.sha256(f"{uid}:{email}".encode()).hexdigest() for uid, email in rows}
part = path.with_suffix(".next")
part.write_text(json.dumps(mapping), encoding="utf-8")
part.replace(path)
