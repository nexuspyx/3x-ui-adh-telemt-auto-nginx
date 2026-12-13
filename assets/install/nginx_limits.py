"""Лимиты штатной конфигурации Nginx. Generated: 18:41.13.12.2026"""
import re
import sys
from pathlib import Path


def configure(text):
    for name, value in (("worker_connections", 8192), ("worker_rlimit_nofile", 65535)):
        pattern = rf"^([ \t]*{name}[ \t]+)[^;\n]+;"
        text, count = re.subn(pattern, rf"\g<1>{value};", text, flags=re.MULTILINE)
        if count == 0:
            if name == "worker_rlimit_nofile":
                text = f"{name} {value};\n" + text
                continue
            text, count = re.subn(r"(?m)^[ \t]*events\s*\{",
                                  rf"\g<0>\n    {name} {value};", text)
        if count != 1:
            raise ValueError(f"Неоднозначная конфигурация {name}")
    return text


if __name__ == "__main__":
    path = Path(sys.argv[1])
    with path.open("r+") as config:
        updated = configure(config.read())
        config.seek(0)
        config.write(updated)
        config.truncate()
