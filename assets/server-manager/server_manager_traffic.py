"""Помесячный учёт трафика по счётчикам локальных инбаундов 3X-UI."""

import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

SAMPLE_HOURS = 6
SAMPLE_INTERVAL = SAMPLE_HOURS * 3600
SAMPLE_GRACE = 120
LOGGER = logging.getLogger(__name__)


def next_sample(timestamp):
    local_time = datetime.fromtimestamp(timestamp)
    slot = local_time.replace(
        hour=local_time.hour // SAMPLE_HOURS * SAMPLE_HOURS,
        minute=0, second=0, microsecond=0,
    )
    return (slot + timedelta(hours=SAMPLE_HOURS)).timestamp()


def month_key(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m")


def month_start(timestamp):
    return datetime.fromtimestamp(timestamp).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0,
    ).timestamp()


def read_counters(database):
    uri = Path(database).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as conn:
        return {
            str(inbound_id): (up, down, reset_at)
            for inbound_id, up, down, reset_at in conn.execute(
                "SELECT id, COALESCE(up, 0), COALESCE(down, 0), "
                "COALESCE(last_traffic_reset_time, 0) "
                "FROM inbounds WHERE node_id IS NULL OR node_id = 0"
            )
        }


def add_traffic(totals, up, down):
    return {**totals, "up": totals["up"] + up, "down": totals["down"] + down}


def accumulate(previous, counters, now):
    month = month_key(now)
    totals = {"up": 0, "down": 0, "since": now, "approximate": False}
    history = {}
    if previous:
        elapsed = now - previous["at"]
        if elapsed <= 0:
            return previous
        old_counters = previous["counters"]
        lost = bool(old_counters.keys() - counters.keys())
        up = down = 0
        for key, (upload, download, reset_at) in counters.items():
            old_up, old_down, old_reset = old_counters.get(key, (0, 0, reset_at))
            reset = reset_at != old_reset or upload < old_up or download < old_down
            up += upload if reset else upload - old_up
            down += download if reset else download - old_down
            lost |= reset

        history = dict(previous["history"])
        if previous["month"] == month:
            totals = add_traffic(previous["totals"], up, down)
        else:
            # Полуночный снимок закрывает предыдущий месяц.
            boundary = month_start(now)
            totals["since"] = boundary
            if now - boundary <= SAMPLE_GRACE and elapsed <= SAMPLE_INTERVAL + SAMPLE_GRACE and not lost:
                history[previous["month"]] = add_traffic(previous["totals"], up, down)
            else:
                history[previous["month"]] = {
                    **previous["totals"], "approximate": True,
                }
                totals["since"] = now
                lost = True
        totals["approximate"] |= lost
    return {"at": now, "month": month, "totals": totals, "history": history, "counters": counters}


class MonthlyTraffic:
    def __init__(self, database, state_path):
        self.database = database
        self.state_path = Path(state_path)
        self.state = None

    def _save(self, state):
        scratch = self.state_path.with_suffix(".next")
        descriptor = os.open(scratch, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(state, file, separators=(",", ":"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(scratch, self.state_path)

    def restore(self):
        if self.state is None:
            try:
                self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass

    def poll(self):
        self.restore()
        now = time.time()
        state = accumulate(self.state, read_counters(self.database), now)
        self._save(state)
        self.state = state

    def run(self):
        was_unavailable = False
        try:
            self.restore()
        except (OSError, ValueError) as error:
            LOGGER.warning("Не удалось прочитать месячный трафик 3X-UI (%s)", type(error).__name__)
        while True:
            deadline = next_sample(time.time())
            while (remaining := deadline - time.time()) > 0:
                time.sleep(remaining)
            if time.time() - deadline > SAMPLE_GRACE:
                continue
            try:
                self.poll()
                was_unavailable = False
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
                if not was_unavailable:
                    LOGGER.warning("Не удалось обновить месячный трафик 3X-UI (%s)", type(error).__name__)
                was_unavailable = True

    def snapshot(self):
        state = self.state
        now = time.time()
        if state is None or state["month"] != month_key(now):
            return None
        return {
            **state["totals"],
            "month": state["month"],
            "stale": now > next_sample(state["at"]) + SAMPLE_GRACE,
            "since": datetime.fromtimestamp(state["totals"]["since"]).strftime("%d.%m.%Y %H:%M"),
            "partial": state["totals"]["since"] > month_start(state["at"]),
        }
