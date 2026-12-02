"""Payment limits, enforced before anything is typed or any SMS is requested.

policy.json (amounts in rial; every key except "payees" is optional = no limit):
  {"max_amount_per_payment": 1500000, "max_total_per_day": 5000000, "max_count_per_day": 12,
   "payees": [{"match": "payment.rmto.ir", "max_amount": 5000000}, {"match": "<merchant name>"},
              {"match": "<merchant name>", "success_on_return": true}]}

success_on_return (per payee, default false): when the bank shows no receipt but hands the browser back to the
payee's own site, the payment is treated as successful (the payee's system verifies it on its side).

Fail-closed: a missing/invalid file is a PolicyError and the payment is refused.
Daily numbers come from the ledger: a payment counts once it reached STARTED/PAID/UNKNOWN
(money may have moved); ABORTED/FAILED/DRYRUN never count.
"""
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

COUNTED = {"STARTED", "PAID", "UNKNOWN"}


class PolicyError(Exception):
    pass


@dataclass(frozen=True)
class Payee:
    match: str
    max_amount: Optional[int] = None
    success_on_return: bool = False


@dataclass(frozen=True)
class Policy:
    payees: Tuple[Payee, ...]
    max_amount_per_payment: Optional[int] = None
    max_total_per_day: Optional[int] = None
    max_count_per_day: Optional[int] = None


def _norm(t: str) -> str:
    t = t.replace("ي", "ی").replace("ك", "ک").replace("‌", " ").lower()
    return " ".join(t.split())


def _limit(d: dict, key: str) -> Optional[int]:
    v = d.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise PolicyError(f"{key} must be a positive integer")
    return v


def load_policy(path: Path) -> Policy:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PolicyError(f"policy file not found: {path}")
    except Exception as e:
        raise PolicyError(f"policy file unreadable ({type(e).__name__})")
    if not isinstance(d, dict):
        raise PolicyError("policy must be a JSON object")
    payees = []
    for e in d.get("payees") or []:
        if not isinstance(e, dict) or not str(e.get("match", "")).strip():
            raise PolicyError("every payee needs a non-empty 'match'")
        soc = e.get("success_on_return", False)
        if not isinstance(soc, bool):
            raise PolicyError("success_on_return must be true or false")
        payees.append(Payee(str(e["match"]).strip(), _limit(e, "max_amount"), soc))
    if not payees:
        raise PolicyError("no payees listed (nothing would be allowed)")
    return Policy(tuple(payees), _limit(d, "max_amount_per_payment"),
                  _limit(d, "max_total_per_day"), _limit(d, "max_count_per_day"))


def matched_payees(policy: Policy, body: str) -> Tuple[Payee, ...]:
    page = _norm(body)
    return tuple(p for p in policy.payees if _norm(p.match) in page)


def check(policy: Policy, body: str, amount: int, today: list) -> Optional[str]:
    """Reason to refuse, or None. `today` = [(pid, amount_rial)] already counted today (Ledger.counted_today)."""
    page = _norm(body)
    hits = [p for p in policy.payees if _norm(p.match) in page]
    if not hits:
        return "payee not allowed by policy"
    caps = [c for c in [policy.max_amount_per_payment] + [p.max_amount for p in hits] if c]
    if caps and amount > min(caps):
        return f"amount {amount:,} is above the limit {min(caps):,}"
    if policy.max_count_per_day and len(today) >= policy.max_count_per_day:
        return f"daily count limit reached ({len(today)} of {policy.max_count_per_day})"
    if policy.max_total_per_day and sum(a for _, a in today) + amount > policy.max_total_per_day:
        return (f"daily total limit: {sum(a for _, a in today):,} already + {amount:,} "
                f"> {policy.max_total_per_day:,}")
    return None


def today_str() -> str:
    return time.strftime("%Y-%m-%d")
