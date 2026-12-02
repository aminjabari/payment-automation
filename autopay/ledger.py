"""Append-only payment ledger: the guard against paying anyone twice.

States for one payment id, in order:
  STARTED  written right BEFORE the final "pay" click
  PAID / FAILED   outcome read from the result page
  UNKNOWN  the click happened but the outcome could not be read
Also non-money terminal states: DRYRUN, ABORTED (nothing was submitted).

PAID, STARTED and UNKNOWN all block a re-run: STARTED/UNKNOWN mean money
may have moved, so a human must check the bank statement first.
"""
import json
import time
from pathlib import Path

BLOCKING = {"PAID", "STARTED", "UNKNOWN"}


class Ledger:
    def __init__(self, path: Path):
        self.path = path

    def _rows(self):
        if not self.path.exists():
            return
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                yield json.loads(line)

    def last_state(self, pid: str):
        state = None
        for r in self._rows():
            if r["id"] == pid:
                state = r
        return state

    def blocked(self, pid: str):
        r = self.last_state(pid)
        return r if r and r["state"] in BLOCKING else None

    def counted_today(self, day: str):
        """[(pid, amount_rial)] for payments that reached STARTED/PAID/UNKNOWN on `day` (YYYY-MM-DD, local)."""
        seen = {}
        for r in self._rows() or []:
            if r["state"] in ("STARTED", "PAID", "UNKNOWN") and str(r.get("at", "")).startswith(day):
                a = str(r.get("amount", ""))
                if r["id"] not in seen or (a.isdigit() and not seen[r["id"]]):
                    seen[r["id"]] = int(a) if a.isdigit() else 0
        return list(seen.items())

    def write(self, pid: str, state: str, **extra) -> None:
        row = {"id": pid, "state": state, "at": time.strftime("%Y-%m-%d %H:%M:%S"), **extra}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
