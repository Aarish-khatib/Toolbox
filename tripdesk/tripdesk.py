#!/usr/bin/env python3
"""TripDesk - itinerary and expense tracking for a trip, with an HTML export.

Data lives in one JSON file per trip (default: the `data` folder next to this file).
Everything is local.

Examples:
  python tripdesk.py new Hyderabad --days 3 --budget 20000 --start 2026-12-10
  python tripdesk.py add Hyderabad --day 1 --time 10:00 --title "Charminar" --cost 300
  python tripdesk.py expense Hyderabad 450 --category food --note "Biryani"
  python tripdesk.py show Hyderabad
  python tripdesk.py show Hyderabad --since 2026-12-10 --until 2026-12-11
  python tripdesk.py list
  python tripdesk.py remove Hyderabad --day 1 --index 2
  python tripdesk.py html Hyderabad -o hyderabad.html

Trip JSON files live in one folder (default: the `data` folder next to this file).
Point somewhere else with `--data FOLDER` or the TRIPDESK_DATA environment variable.
Money is parsed straight to `Decimal` (never binary floats) and every total is a
decimal sum, so nothing drifts by float rounding. Amounts are written back as JSON
numbers whenever a float round-trips to the value that was typed, and as an exact
decimal string for values a 64-bit float cannot hold (a 17-digit budget, say).
`expense` refuses to log the same spend twice (same date, amount, category, note).
Exit codes: 0 success, 1 error (message on stderr), 2 argparse usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import partial
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SYMBOLS = {
    "INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥",
    "AED": "AED ", "SGD": "S$", "AUD": "A$", "CAD": "C$",
}


def default_data_dir() -> str:
    return os.environ.get("TRIPDESK_DATA", str(Path(__file__).resolve().parent / "data"))


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "trip"


CENTS = Decimal("0.01")
PERCENT = Decimal(100)
ZERO = Decimal(0)
MAX_AMOUNT_INPUT_CHARS = 256
MAX_AMOUNT_TEXT_CHARS = 128
MAX_AMOUNT_INTEGER_DIGITS = 24


def decimal_text_length(value: Decimal) -> int:
    """Size of the non-exponent decimal form, without formatting or allocation."""
    if value.is_zero():
        return 1
    parts = value.as_tuple()
    exponent = parts.exponent
    digits = len(parts.digits)
    integer_digits = max(1, digits + exponent)
    fraction_digits = max(0, -exponent)
    return parts.sign + integer_digits + (1 + fraction_digits if fraction_digits else 0)


def amount_within_limits(value: Decimal) -> bool:
    """Bound decimal rendering and formatting to safe, practical money values."""
    if value.is_zero():
        return True
    integer_digits = max(0, value.adjusted() + 1)
    return (integer_digits <= MAX_AMOUNT_INTEGER_DIGITS
            and decimal_text_length(value) <= MAX_AMOUNT_TEXT_CHARS)


def to_decimal(value: object) -> Decimal | None:
    """Exact decimal for a JSON number/string amount, or None when it is not finite.

    Money is written as JSON numbers when a float round-trips to the typed value
    (0.1 + 0.2 != 0.3 in binary floats), otherwise as an exact decimal string;
    converting through str() keeps the cents the user typed, and rejecting
    NaN/inf keeps every total renderable.
    """
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        dec = Decimal(str(value).strip())
    except (AttributeError, InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def money(amount: object, currency: str) -> str:
    """Render an amount with its currency symbol, rounding half-up to 2 decimals."""
    code = str(currency).strip().upper()
    symbol = SYMBOLS.get(code, f"{code} ")
    dec = to_decimal(amount)
    if dec is None:                      # corrupt/hand-edited file: never crash
        return f"{symbol}n/a"
    dec = dec.quantize(CENTS, rounding=ROUND_HALF_UP)
    sign = "-" if dec < 0 else ""
    if dec == dec.to_integral_value():
        return f"{sign}{symbol}{int(abs(dec)):,}"
    return f"{sign}{symbol}{abs(dec):,.2f}"


def esc(value: object) -> str:
    """HTML-escape any value (quotes included) for text nodes - XSS-safe output."""
    return html.escape(str(value), quote=True)


def money_arg(text: str, label: str = "amount") -> Decimal:
    """argparse type for a money value: an exact decimal, NaN/inf rejected.

    Parsing straight to Decimal instead of float is what keeps a typed amount
    such as 0.1 or 9007199254740993 exact all the way into the JSON file.
    """
    if len(text) > MAX_AMOUNT_INPUT_CHARS:
        raise argparse.ArgumentTypeError(
            f"{label} text must be no longer than {MAX_AMOUNT_INPUT_CHARS} characters"
        )
    try:
        value = Decimal(text.strip())
    except (InvalidOperation, ValueError):
        raise argparse.ArgumentTypeError(f"{label} must be a number") from None
    if not value.is_finite():
        raise argparse.ArgumentTypeError(f"{label} must be a finite number")
    if not amount_within_limits(value):
        raise argparse.ArgumentTypeError(
            f"{label} must fit within {MAX_AMOUNT_INTEGER_DIGITS} integer digits "
            f"and a {MAX_AMOUNT_TEXT_CHARS}-character decimal representation"
        )
    return value


def json_amount(value: object) -> float | str:
    """A JSON-storable amount: a number when a float keeps every digit that was
    typed, otherwise an exact decimal string (JSON numbers are only 64-bit
    floats). `to_decimal` reads both forms back exactly."""
    dec = to_decimal(value)
    if dec is None:
        return 0
    if not amount_within_limits(dec):
        raise ValueError(
            f"amount must fit within {MAX_AMOUNT_INTEGER_DIGITS} integer digits "
            f"and a {MAX_AMOUNT_TEXT_CHARS}-character decimal representation"
        )
    try:
        if Decimal(str(float(dec))) == dec:
            return float(dec)
    except (OverflowError, ValueError):
        pass
    return format(dec, "f")


def parse_date(value: str, label: str = "date") -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"error: invalid {label} {value!r}; use YYYY-MM-DD")


def unique_path(data_dir: Path, name: str) -> Path:
    """File for `name`, refusing to reuse a slug that already belongs to another trip.

    'A_B' and 'A B' both slugify to `a-b`, so the second create would silently
    overwrite the first trip. A six-hex digest suffix keeps the file name stable
    and human-readable, while every existing single-file trip keeps its current
    path. A name that only differs in case ('HYDERABAD') never gets here: `new`
    rejects it first because trip lookup is case-insensitive."""
    data_dir = data_dir.expanduser().resolve()
    base = data_dir / f"{slugify(name)}.json"
    if not base.exists():
        return base
    try:
        existing = json.loads(base.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        existing = {}
    if existing.get("name") == name:
        return base
    suffix = hashlib.blake2b(name.strip().lower().encode("utf-8"), digest_size=3).hexdigest()[:7]
    candidate = data_dir / f"{slugify(name)}-{suffix}.json"
    return candidate


def find_trips(data_dir: Path) -> list[dict]:
    """Every readable trip in the folder, each with its `_path` recorded."""
    trips: list[dict] = []
    data_dir = data_dir.expanduser().resolve()
    if not data_dir.exists():
        return trips
    for path in sorted(data_dir.glob("*.json")):
        try:
            trip = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(trip, dict):
            trips.append(dict(trip, _path=path))
    return trips


def trip_files(data_dir: Path, name: str) -> list[Path]:
    """All files whose stored trip name is `name` (case-insensitive; ambiguity check)."""
    wanted = name.strip().lower()
    return [trip["_path"] for trip in find_trips(data_dir)
            if str(trip.get("name", "")).lower() == wanted]


def resolve_trip_path(data_dir: Path, name: str) -> Path | None:
    matches = trip_files(data_dir, name)
    if len(matches) > 1:
        raise SystemExit(
            f"error: {len(matches)} trips are named {name!r}; "
            f"rename one of {', '.join(sorted(p.name for p in matches))}"
        )
    return matches[0] if matches else None


def load_trip(args: argparse.Namespace) -> dict:
    data_dir = Path(args.data).expanduser().resolve()
    path = resolve_trip_path(data_dir, args.name)
    if path is None:
        path = data_dir / f"{slugify(args.name)}.json"
        if not path.exists():
            raise SystemExit(
                f"error: trip {args.name!r} not found. Create it with: "
                f'python tripdesk.py new "{args.name}" --days 3'
            )
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"error: could not read {path}: {exc}")


def save_trip(args: argparse.Namespace, trip: dict) -> Path:
    data_dir = Path(args.data).expanduser().resolve()
    path = resolve_trip_path(data_dir, args.name)
    if path is None:
        path = unique_path(data_dir, args.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trip, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def command_new(args: argparse.Namespace) -> int:
    data_dir = Path(args.data).expanduser().resolve()
    others = trip_files(data_dir, args.name)
    if len(others) > 1:
        raise SystemExit(
            f"error: {len(others)} trips are named {args.name!r}; "
            f"rename one of {', '.join(sorted(p.name for p in others))}"
        )
    path = others[0] if others else unique_path(data_dir, args.name)
    if path.exists() and not others:
        raise SystemExit(
            f"error: {path} already exists but is not a matching trip; "
            "refusing to replace an unrecognized file"
        )
    if others and not args.force:
        raise SystemExit(
            f"error: a trip named {args.name!r} already exists as {others[0].name} "
            "(use --force to replace it)"
        )
    if args.days < 1:
        raise SystemExit("error: --days must be at least 1")
    if args.budget < 0:
        raise SystemExit("error: --budget cannot be negative")
    start = parse_date(args.start, "start date") if args.start else date.today()

    if others:
        old_trip = load_trip(argparse.Namespace(data=str(data_dir), name=args.name))
        old_name = str(old_trip.get("name", args.name))
        if not confirm_destructive(
            f"Replace trip {old_name!r} in {path.name}? This replaces the entire trip "
            "including its itinerary, expenses, dates, budget, and settings.",
            assume_yes=args.yes,
        ):
            print("Cancelled; the existing trip was left unchanged.", file=sys.stderr)
            return 1

    trip = {
        "name": args.name,
        "slug": slugify(args.name),
        "currency": args.currency.upper(),
        "budget": json_amount(args.budget),
        "days": args.days,
        "start_date": start.isoformat(),
        "created": datetime.now().isoformat(timespec="seconds"),
        "itinerary": [],
        "expenses": [],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trip, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Created {args.name} ({args.days} days, {money(args.budget, args.currency)})")
    print(f"Data: {path}")
    return 0


def confirm_destructive(prompt: str, *, assume_yes: bool) -> bool:
    """Require an explicit confirmation in a terminal or the `--yes` opt-in."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print(
            f"error: {prompt} Confirmation requires an interactive terminal; "
            "rerun with --yes to confirm explicitly",
            file=sys.stderr,
        )
        return False
    try:
        answer = input(f"{prompt}\nContinue? [y/N] ").strip().casefold()
    except (EOFError, OSError):
        print(
            f"error: {prompt} Confirmation was unavailable; "
            "rerun with --yes to confirm explicitly",
            file=sys.stderr,
        )
        return False
    return answer in {"y", "yes"}


def command_add(args: argparse.Namespace) -> int:
    trip = load_trip(args)
    if not 1 <= args.day <= trip.get("days", 1):
        raise SystemExit(f"error: --day must be between 1 and {trip.get('days', 1)}")
    if args.cost < 0:
        raise SystemExit("error: --cost cannot be negative")
    if not args.title.strip():
        raise SystemExit("error: --title cannot be empty")
    if args.time and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", args.time):
        raise SystemExit("error: --time must be HH:MM (24-hour)")

    trip["itinerary"].append({
        "day": args.day,
        "time": args.time,
        "title": args.title.strip(),
        "notes": args.notes.strip(),
        "cost": json_amount(args.cost),
    })
    path = save_trip(args, trip)
    print(f"Added to day {args.day}: {args.title.strip()}")
    print(f"Saved: {path}")
    return 0


def same_expense(left: dict, right: dict) -> bool:
    """True when two entries describe the same spend (date, amount, category, note).

    `450`, `450.0` and `"450.00"` all count as the same amount, so a hand-edited
    file cannot sneak a duplicate past this check.
    """
    def form(entry: dict) -> tuple:
        return (
            str(entry.get("date", "")).strip(),
            to_decimal(entry.get("amount", 0)) or ZERO,
            str(entry.get("category", "other")).strip().lower(),
            str(entry.get("note", "")).strip(),
        )

    return form(left) == form(right)


def command_expense(args: argparse.Namespace) -> int:
    if args.amount <= 0:
        raise SystemExit("error: amount must be greater than zero")
    trip = load_trip(args)
    spent_on = parse_date(args.date, "expense date") if args.date else date.today()
    entry = {
        "date": spent_on.isoformat(),
        "amount": json_amount(args.amount),
        "category": args.category.strip().lower() or "other",
        "note": args.note.strip(),
    }
    if any(same_expense(entry, old) for old in trip.get("expenses", [])):
        raise SystemExit(
            f"error: {entry['category']} {money(entry['amount'], trip.get('currency', 'INR'))} "
            f"on {entry['date']} is already logged; change the note if it is a separate spend"
        )
    trip["expenses"].append(entry)
    path = save_trip(args, trip)
    print(f"Logged {money(args.amount, trip.get('currency', 'INR'))} ({args.category})")
    print(f"Saved: {path}")
    return 0


def command_remove(args: argparse.Namespace) -> int:
    trip = load_trip(args)
    day_items = sorted(
        (item for item in trip.get("itinerary", []) if item.get("day") == args.day),
        key=lambda item: (item.get("time") or "99:99", item.get("title", "")),
    )
    if not 1 <= args.index <= len(day_items):
        raise SystemExit(f"error: day {args.day} has {len(day_items)} item(s); --index out of range")
    target = day_items[args.index - 1]
    title = str(target.get("title", "(untitled)"))
    if not confirm_destructive(
        f"Remove itinerary item {title!r} from trip {trip.get('name', args.name)!r}, "
        f"day {args.day} (item {args.index})?",
        assume_yes=args.yes,
    ):
        print("Cancelled; the itinerary was left unchanged.", file=sys.stderr)
        return 1
    # identity, not equality: two byte-identical items must lose exactly the one
    # that was picked, never whichever one happens to compare equal first
    trip["itinerary"] = [item for item in trip["itinerary"] if item is not target]
    save_trip(args, trip)
    print(f"Removed from day {args.day}: {title}")
    return 0


def totals(trip: dict) -> tuple[Decimal, Decimal, Decimal]:
    """(budget, spent, planned) in exact decimals - no float drift anywhere.

    spend and planned come straight from the appended expense/itinerary entries,
    so they always agree with what `add`/`expense` recorded."""
    spent = sum(
        (to_decimal(expense.get("amount", 0)) or ZERO for expense in trip.get("expenses", [])),
        ZERO,
    )
    planned = sum(
        (to_decimal(item.get("cost", 0)) or ZERO for item in trip.get("itinerary", [])),
        ZERO,
    )
    budget = to_decimal(trip.get("budget", 0)) or ZERO
    return budget, spent, planned


def date_range(args: argparse.Namespace) -> tuple[date | None, date | None]:
    """Inclusive (since, until) bounds from --since/--until/--recent, else (None, None).

    With no filter at all the whole trip is shown, so existing behaviour is
    unchanged; a filter only narrows the *expenses* that are listed, while
    budget, spent and category totals stay whole-trip facts.
    """
    since = parse_date(args.since, "--since date") if args.since else None
    until = parse_date(args.until, "--until date") if args.until else None
    if args.recent is not None:
        if args.recent < 1:
            raise SystemExit("error: --recent must be at least 1 day")
        today = date.today()
        recent_from = today - timedelta(days=args.recent - 1)
        since = max(since or recent_from, recent_from)
        until = min(until or today, today)
    if since is not None and until is not None and since > until:
        raise SystemExit("error: --since is after --until")
    return since, until


def in_range(entry: dict, since: date | None, until: date | None) -> bool:
    try:
        when = date.fromisoformat(str(entry.get("date", "")))
    except ValueError:
        return False                       # a hand-edited, unparseable date
    return (since is None or when >= since) and (until is None or when <= until)


def filter_expenses(trip: dict, since: date | None, until: date | None) -> list[dict]:
    """Trip expenses, optionally narrowed to a date window (all of them by default)."""
    expenses = trip.get("expenses", [])
    if since is None and until is None:
        return list(expenses)
    return [entry for entry in expenses if in_range(entry, since, until)]


def filter_note(count: int, total: int, since: date | None, until: date | None) -> str:
    """Describe filtered counts and closed or open-ended date boundaries."""
    if since is None and until is None:
        return ""
    if since is not None and until is not None:
        bounds = f"{since.isoformat()} to {until.isoformat()}"
    elif since is not None:
        bounds = f"since {since.isoformat()} onward"
    else:
        bounds = f"through {until.isoformat()}"
    return f" ({count} of {total} shown, {bounds})"


def trip_dates(trip: dict) -> str:
    start_value = trip.get("start_date")
    days = int(trip.get("days", 1))
    if not start_value:
        return f"{days} day{'s' if days != 1 else ''}"
    try:
        start = date.fromisoformat(start_value)
    except ValueError:
        return f"{days} day{'s' if days != 1 else ''}"
    end = start + timedelta(days=max(0, days - 1))
    if days == 1:
        return start.strftime("%a, %d %b %Y")
    return f"{start.strftime('%d %b')} – {end.strftime('%d %b %Y')} · {days} days"


def command_show(args: argparse.Namespace) -> int:
    trip = load_trip(args)
    since, until = date_range(args)
    currency = trip.get("currency", "INR")
    budget, spent, planned = totals(trip)
    days = int(trip.get("days", 1))

    print(f"{trip.get('name', args.name)}")
    print(trip_dates(trip))
    print()
    if budget > 0:
        left = budget - spent
        percent = spent * PERCENT / budget
        print(
            f"Budget {money(budget, currency)}   Spent {money(spent, currency)}   "
            f"Left {money(left, currency)} ({percent.quantize(Decimal('1'), rounding=ROUND_HALF_UP)}% used)"
        )
    else:
        print(f"Spent {money(spent, currency)}   (no budget set)")
    print(f"Planned itinerary costs: {money(planned, currency)}")
    print()

    for day in range(1, days + 1):
        items = sorted(
            (item for item in trip.get("itinerary", []) if item.get("day") == day),
            key=lambda item: (item.get("time") or "99:99", item.get("title", "")),
        )
        print(f"Day {day}")
        if not items:
            print("  (nothing planned)")
        for index, item in enumerate(items, start=1):
            stamp = f"{item['time']}  " if item.get("time") else "      "
            cost_dec = to_decimal(item.get("cost", 0))
            cost = f"  {money(cost_dec, currency):>12}" if cost_dec else ""
            print(f"  [{index}] {stamp}{item.get('title', '(untitled)')}{cost}")
            if item.get("notes"):
                print(f"        {item['notes']}")
        print()

    all_expenses = trip.get("expenses", [])
    expenses = filter_expenses(trip, since, until)
    if expenses:
        print(f"Expenses{filter_note(len(expenses), len(all_expenses), since, until)}")
        by_category: dict[str, Decimal] = {}
        for expense in expenses:
            category = expense.get("category", "other")
            amount = to_decimal(expense.get("amount", 0)) or ZERO
            by_category[category] = by_category.get(category, ZERO) + amount
            note = f"  {expense['note']}" if expense.get("note") else ""
            print(
                f"  {expense.get('date', '')}  {money(amount, currency):>12}"
                f"  {category}{note}"
            )
        print("\nBy category")
        for category, amount in sorted(by_category.items(), key=lambda pair: -pair[1]):
            print(f"  {category:<12} {money(amount, currency)}")
    else:
        if (since is not None or until is not None) and all_expenses:
            print(
                "No expenses match this date filter"
                f"{filter_note(0, len(all_expenses), since, until)}."
            )
        else:
            print("No expenses logged yet.")
    return 0


def command_list(args: argparse.Namespace) -> int:
    data_dir = Path(args.data).expanduser().resolve()
    trips = find_trips(data_dir)
    if not trips:
        print("No trips yet. Create one with: python tripdesk.py new <name> --days 3")
        return 0
    for trip in trips:
        budget, spent, _ = totals(trip)
        currency = trip.get("currency", "INR")
        budget_text = money(budget, currency) if budget else "no budget"
        print(
            f"{trip.get('name', '?'):<24} {trip.get('days', 1):>2} days   "
            f"budget {budget_text:<12} spent {money(spent, currency)}"
        )
    return 0


HTML_HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { --ink:#292524; --muted:#78716c; --paper:#fffdf8; --card:#ffffff;
          --line:#e7e1d5; --accent:#0f766e; --accent-soft:#ccfbf1; --sand:#f5efe3; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--sand); color:var(--ink);
         font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }
  .page { max-width:860px; margin:32px auto; background:var(--paper);
          border:1px solid var(--line); border-radius:20px; overflow:hidden;
          box-shadow:0 20px 60px #29252414; }
  header { padding:40px 44px 32px; background:linear-gradient(135deg,#0f766e,#115e59);
           color:#f0fdfa; }
  header .eyebrow { text-transform:uppercase; letter-spacing:.14em; font-size:11px;
                    opacity:.75; margin-bottom:10px; }
  header h1 { margin:0 0 8px; font-size:36px; letter-spacing:-.03em; line-height:1.1; }
  header .dates { opacity:.85; font-size:15px; }
  .cards { display:grid; grid-template-columns:repeat(4,1fr); gap:12px;
           padding:24px 44px 8px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:14px;
          padding:14px 16px; }
  .card .label { font-size:11px; text-transform:uppercase; letter-spacing:.08em;
                 color:var(--muted); margin-bottom:6px; }
  .card .value { font-size:20px; font-weight:650; letter-spacing:-.02em; }
  .bar { margin:14px 44px 4px; height:8px; background:var(--accent-soft);
         border-radius:999px; overflow:hidden; }
  .bar span { display:block; height:100%; background:var(--accent); border-radius:999px; }
  .bar-label { margin:0 44px 8px; color:var(--muted); font-size:12px; }
  main { padding:24px 44px 44px; }
  h2 { font-size:13px; text-transform:uppercase; letter-spacing:.12em;
       color:var(--muted); margin:28px 0 12px; }
  .day { border-top:1px solid var(--line); padding:18px 0 6px; }
  .day h3 { margin:0 0 12px; font-size:17px; }
  .item { display:flex; gap:14px; padding:8px 0; }
  .time { flex:0 0 62px; font-family:ui-monospace,Consolas,monospace; font-size:12px;
          color:var(--accent); padding-top:3px; }
  .item .title { font-weight:600; }
  .item .notes { color:var(--muted); font-size:14px; margin-top:3px; }
  .item .cost { margin-left:auto; font-size:13px; color:var(--muted); white-space:nowrap; }
  .empty { color:var(--muted); font-style:italic; padding:8px 0 14px; }
  .caption { color:var(--muted); font-size:12px; margin:0 0 10px; }
  table { width:100%; table-layout:fixed; border-collapse:collapse; font-size:14px; }
  th, td { text-align:left; padding:10px 8px; border-bottom:1px solid var(--line); }
  .expense-note { overflow-wrap:anywhere; word-break:break-word; }
  th { color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:.08em; }
  td.amount, th.amount { text-align:right; font-variant-numeric:tabular-nums; }
  .chips { display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }
  .chip { background:var(--accent-soft); color:#115e59; border-radius:999px;
          padding:5px 12px; font-size:12px; }
  footer { padding:0 44px 36px; color:var(--muted); font-size:11px; }
  @media (max-width:640px) {
    .page { margin:0; border-radius:0; border:0; }
    header, .cards, main, footer { padding-left:22px; padding-right:22px; }
    .cards { grid-template-columns:repeat(2,1fr); }
    .bar, .bar-label { margin-left:22px; margin-right:22px; }
    header h1 { font-size:28px; }
  }
  @media print { body { background:#fff; } .page { box-shadow:none; border:0; margin:0; } }
</style>
</head>
<body>
<div class="page">
"""

HTML_TAIL = """</div>
</body>
</html>
"""


def render_html(trip: dict, since: date | None = None,
                  until: date | None = None) -> str:
    """Build the export page. Every user-controlled value goes through esc().

    esc() escapes &, <, > and both quote characters, so a note containing
    `<script>` or `" onmouseover="` renders as visible text instead of markup.
    `since`/`until` narrow only the listed expenses; the cards keep whole-trip
    totals."""
    currency = trip.get("currency", "INR")
    budget, spent, planned = totals(trip)
    left = budget - spent
    percent = min(PERCENT, spent * PERCENT / budget) if budget > 0 else ZERO
    days = int(trip.get("days", 1))
    start_value = trip.get("start_date")
    start_date = None
    if start_value:
        try:
            start_date = date.fromisoformat(start_value)
        except ValueError:
            start_date = None

    cards = [
        ("Budget", money(budget, currency) if budget else "Not set"),
        ("Spent", money(spent, currency)),
        ("Left", money(left, currency) if budget else "—"),
        ("Planned", money(planned, currency)),
    ]
    card_html = "".join(
        f'<div class="card"><div class="label">{esc(label)}</div>'
        f'<div class="value">{esc(value)}</div></div>'
        for label, value in cards
    )

    day_blocks: list[str] = []
    for day in range(1, days + 1):
        items = sorted(
            (item for item in trip.get("itinerary", []) if item.get("day") == day),
            key=lambda item: (item.get("time") or "99:99", item.get("title", "")),
        )
        heading = f"Day {day}"
        if start_date:
            heading += f" · {esc((start_date + timedelta(days=day - 1)).strftime('%a, %d %b'))}"
        if not items:
            body = '<div class="empty">Nothing planned yet.</div>'
        else:
            rows = []
            for item in items:
                cost = (
            f'<div class="cost">{esc(money(to_decimal(item.get("cost", 0)), currency))}</div>'
                    if item.get("cost") else ""
                )
                notes = (
                    f'<div class="notes">{esc(item["notes"])}</div>'
                    if item.get("notes") else ""
                )  # esc() is the XSS guard: notes are user text, never markup
                rows.append(
                    f'<div class="item"><div class="time">{esc(item.get("time") or "—")}</div>'
                    f'<div><div class="title">{esc(item.get("title", "(untitled)"))}</div>'
                    f'{notes}</div>{cost}</div>'
                )
            body = "".join(rows)
        day_blocks.append(f'<div class="day"><h3>{heading}</h3>{body}</div>')

    all_expenses = trip.get("expenses", [])
    expenses = filter_expenses(trip, since, until)
    if expenses:
        rows = "".join(
            f"<tr><td>{esc(expense.get('date', ''))}</td>"
            f"<td>{esc(expense.get('category', 'other'))}</td>"
            f"<td class=\"expense-note\">{esc(expense.get('note', ''))}</td>"
            f'<td class="amount">{esc(money(to_decimal(expense.get("amount", 0)), currency))}</td></tr>'
            for expense in sorted(expenses, key=lambda item: item.get("date", ""))
        )
        expenses_html = (
            "<h2>Expenses</h2><table><thead><tr><th>Date</th><th>Category</th>"
            "<th>Note</th><th class=\"amount\">Amount</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
        )
        note = filter_note(len(expenses), len(all_expenses), since, until)
        if note:
            expenses_html += f'<div class="caption">{esc(note.strip())}</div>'
        by_category: dict[str, Decimal] = {}
        for expense in expenses:
            category = expense.get("category", "other")
            by_category[category] = by_category.get(category, ZERO) + (
                to_decimal(expense.get("amount", 0)) or ZERO)
        chips = "".join(
            f'<span class="chip">{esc(category)} · {esc(money(amount, currency))}</span>'
            for category, amount in sorted(by_category.items(), key=lambda pair: -pair[1])
        )
        expenses_html += f'<div class="chips">{chips}</div>'
    else:
        if (since is not None or until is not None) and all_expenses:
            message = (
                "No expenses match this date filter"
                f"{filter_note(0, len(all_expenses), since, until)}."
            )
        else:
            message = "No expenses logged yet."
        expenses_html = f'<h2>Expenses</h2><div class="empty">{esc(message)}</div>'

    bar = ""
    if budget > 0:
        shown = max(ZERO, min(PERCENT, percent)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
        bar = (
            f'<div class="bar"><span style="width:{shown}%"></span></div>'
            f'<div class="bar-label">{percent.quantize(Decimal("1"), rounding=ROUND_HALF_UP)}% of budget used</div>'
        )

    title = trip.get("name", "Trip")
    return (
        HTML_HEAD.replace("__TITLE__", esc(title))
        + f'<header><div class="eyebrow">Trip plan</div><h1>{esc(title)}</h1>'
        + f'<div class="dates">{esc(trip_dates(trip))}</div></header>'
        + f'<div class="cards">{card_html}</div>{bar}'
        + f'<main><h2>Itinerary</h2>{"".join(day_blocks)}{expenses_html}</main>'
        + '<footer>Generated by TripDesk · local data, no cloud.</footer>'
        + HTML_TAIL
    )


def command_html(args: argparse.Namespace) -> int:
    trip = load_trip(args)
    since, until = date_range(args)
    # Default export lands in the script's directory, never in the current
    # working directory, so running from a different folder cannot litter it.
    output = (Path(args.output).expanduser() if args.output
              else Path(__file__).resolve().parent / f"{slugify(trip.get('name', args.name))}.html")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_html(trip, since, until), encoding="utf-8")
    print(f"Wrote {output.resolve()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", default=default_data_dir(), help="folder for trip JSON files")

    parser = argparse.ArgumentParser(
        prog="tripdesk", description="Plan a trip, track expenses, export a printable page."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    budget_type = partial(money_arg, label="--budget")
    cost_type = partial(money_arg, label="--cost")
    amount_type = money_arg

    p_new = sub.add_parser("new", parents=[common], help="create a trip")
    p_new.add_argument("name", help="trip name (used to build the file name)")
    p_new.add_argument("--days", type=int, default=3, help="trip length in days (default: 3)")
    p_new.add_argument("--budget", type=budget_type, default=0,
                       help="planned total, 0 means no budget (default: 0)")
    p_new.add_argument("--currency", default="INR",
                       help="ISO code for the money symbol, e.g. USD (default: INR)")
    p_new.add_argument("--start", help="start date YYYY-MM-DD (default: today)")
    p_new.add_argument("--force", action="store_true",
                       help="replace an existing trip that has the same name or slug")
    p_new.add_argument("--yes", action="store_true",
                       help="confirm replacing an existing trip without prompting")

    p_add = sub.add_parser("add", parents=[common], help="add an itinerary item")
    p_add.add_argument("name", help="trip to add to")
    p_add.add_argument("--day", type=int, required=True, help="day number, 1-based")
    p_add.add_argument("--time", default="", help="HH:MM (24-hour), optional")
    p_add.add_argument("--title", required=True, help="what happens (planned, not yet spent)")
    p_add.add_argument("--notes", default="", help="extra detail shown under the item")
    p_add.add_argument("--cost", type=cost_type, default=0,
                       help="planned cost in the trip currency (default: 0)")

    p_expense = sub.add_parser("expense", parents=[common], help="log an expense")
    p_expense.add_argument("name", help="trip to log against")
    p_expense.add_argument("amount", type=amount_type,
                           help="amount actually spent, greater than zero")
    p_expense.add_argument("--category", default="other", help="spending category (default: other)")
    p_expense.add_argument("--note", default="", help="short description, optional")
    p_expense.add_argument("--date", help="YYYY-MM-DD (default: today)")

    p_show = sub.add_parser("show", parents=[common], help="print the trip")
    p_show.add_argument("name", help="trip to print")
    p_show.add_argument("--since", help="list expenses on/after YYYY-MM-DD only")
    p_show.add_argument("--until", help="list expenses on/before YYYY-MM-DD only")
    p_show.add_argument("--recent", type=int,
                        help="list expenses from the last N days, today included")

    p_html = sub.add_parser("html", parents=[common], help="export a standalone HTML page")
    p_html.add_argument("name", help="trip to export")
    p_html.add_argument("-o", "--output",
                        help="output file (default: <trip>.html next to this script)")
    p_html.add_argument("--since", help="export expenses on/after YYYY-MM-DD only")
    p_html.add_argument("--until", help="export expenses on/before YYYY-MM-DD only")
    p_html.add_argument("--recent", type=int,
                        help="export expenses from the last N days, today included")

    p_list = sub.add_parser("list", parents=[common], help="list all trips")

    p_remove = sub.add_parser("remove", parents=[common], help="remove an itinerary item")
    p_remove.add_argument("name", help="trip to edit")
    p_remove.add_argument("--day", type=int, required=True, help="day number the item is on")
    p_remove.add_argument("--index", type=int, required=True,
                          help="1-based index shown by 'show'")
    p_remove.add_argument("--yes", action="store_true",
                          help="confirm removing the item without prompting")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "new":
        return command_new(args)
    if args.command == "add":
        return command_add(args)
    if args.command == "expense":
        return command_expense(args)
    if args.command == "show":
        return command_show(args)
    if args.command == "html":
        return command_html(args)
    if args.command == "list":
        return command_list(args)
    if args.command == "remove":
        return command_remove(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
