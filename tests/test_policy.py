"""Payment policy + ledger daily counters. No browser, no network.   python tests/test_policy.py"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopay import policy  # noqa: E402
from autopay.ledger import Ledger  # noqa: E402

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {name} {extra if not cond else ''}")


tmp = Path(tempfile.mkdtemp())
real = policy.load_policy(Path(__file__).resolve().parent.parent / "policy.json")
RMTO = "نام پذیرنده\nسازمان راهداری\nآدرس وب\npayment.rmto.ir"
EDU = "نام پذیرنده:\nاستعلام مدرک تحصیلی آموزش و پرورش"

check("real policy.json: 1,500,000 / 12 per day", real.max_amount_per_payment == 1_500_000 and real.max_count_per_day == 12)
check("rmto 1,000,000 ok", policy.check(real, RMTO, 1_000_000, []) is None)
check("edu 1,000,000 ok (Arabic ي/ك variant too)", policy.check(real, EDU.replace("ی", "ي"), 1_000_000, []) is None)
check("exactly the cap is ok", policy.check(real, RMTO, 1_500_000, []) is None)
check("above the cap refused", "above the limit" in (policy.check(real, RMTO, 1_500_001, []) or ""))
check("unknown payee refused", policy.check(real, "نام پذیرنده: یک فروشگاه", 1000, []) == "payee not allowed by policy")
check("11 today ok, 12 today refused",
      policy.check(real, RMTO, 1000, [(str(i), 1) for i in range(11)]) is None
      and "daily count" in (policy.check(real, RMTO, 1000, [(str(i), 1) for i in range(12)]) or ""))

p2 = policy.Policy((policy.Payee("x", 500), policy.Payee("y")), 1000, 1500, None)
check("payee cap lower than global wins", "above the limit 500" in (policy.check(p2, "x", 600, []) or ""))
check("daily total limit", "daily total" in (policy.check(p2, "y", 800, [("a", 800)]) or ""))
check("daily total just fits", policy.check(p2, "y", 700, [("a", 800)]) is None)

f_soc = tmp / "soc.json"
f_soc.write_text('{"payees":[{"match":"tvto"},{"match":"rmto","success_on_return":true}]}', encoding="utf-8")
ps = policy.load_policy(f_soc)
check("success_on_return is false unless set, true when set", [x.success_on_return for x in ps.payees] == [False, True])
check("matched_payees returns only the payees found on the page",
      [x.match for x in policy.matched_payees(ps, "نام پذیرنده TVTO")] == ["tvto"]
      and [x.match for x in policy.matched_payees(ps, "payment.rmto.ir")] == ["rmto"])
check("the live policy's existing payees do not get the rule by accident", not any(x.success_on_return for x in real.payees))

for name, body in [("missing file", None), ("bad json", "{"), ("no payees", '{"payees": []}'),
                   ("zero limit", '{"payees":[{"match":"a"}],"max_count_per_day":0}'),
                   ("string limit", '{"payees":[{"match":"a"}],"max_amount_per_payment":"5"}'),
                   ("empty match", '{"payees":[{"match":" "}]}'),
                   ("non-boolean success_on_return", '{"payees":[{"match":"a","success_on_return":"yes"}]}')]:
    f = tmp / (name.replace(" ", "_") + ".json")
    if body is not None:
        f.write_text(body, encoding="utf-8")
    try:
        policy.load_policy(f)
        check(f"{name} -> PolicyError", False)
    except policy.PolicyError:
        check(f"{name} -> PolicyError (fail-closed)", True)

L = Ledger(tmp / "l.jsonl")
day = policy.today_str()
rows = [("1", "STARTED", day, 100), ("1", "PAID", day, 100), ("2", "ABORTED", day, 7), ("3", "FAILED", day, 8),
        ("4", "UNKNOWN", day, 300), ("5", "STARTED", "2000-01-01", 999), ("6", "DRYRUN", day, 5)]
with (tmp / "l.jsonl").open("w", encoding="utf-8") as fh:
    for pid, st, at, amt in rows:
        fh.write(json.dumps({"id": pid, "state": st, "at": at + " 10:00:00", "amount": str(amt)}) + "\n")
c = dict(L.counted_today(day))
check("counts STARTED->PAID once, UNKNOWN; not ABORTED/FAILED/DRYRUN/other days", c == {"1": 100, "4": 300}, str(c))
check("empty ledger -> []", Ledger(tmp / "none.jsonl").counted_today(day) == [])

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
