# TripDesk

A local itinerary and expense tracker for one trip at a time, with a printable HTML
summary. No account, no sync, no spreadsheet formulas.

## Create

```powershell
python tripdesk.py new Hyderabad --days 3 --budget 20000 --start 2026-12-10
```

Data is stored in `tripdesk/data/hyderabad.json`. Use `--data <folder>` or
`TRIPDESK_DATA` to keep trips elsewhere.

## Plan

```powershell
python tripdesk.py add Hyderabad --day 1 --time 10:00 --title "Charminar" --notes "Tickets on arrival" --cost 300
python tripdesk.py add Hyderabad --day 1 --time 13:30 --title "Biryani at Shadab" --cost 600
python tripdesk.py add Hyderabad --day 2 --time 09:00 --title "Golconda Fort" --cost 250
```

Times are optional. Costs are planned amounts, kept separate from actual expenses.

## Track

```powershell
python tripdesk.py expense Hyderabad 450 --category food --note "Biryani"
python tripdesk.py expense Hyderabad 120 --category transport --note "Auto to Charminar"
python tripdesk.py show Hyderabad
python tripdesk.py list
```

`show` prints the day-by-day plan, budget remaining, expenses, and per-category totals.

## Export

```powershell
python tripdesk.py html Hyderabad -o hyderabad.html
```

A standalone, responsive page with the itinerary timeline, budget cards, expense table,
and category chips. Opens in any browser; prints cleanly.

## Remove an item

```powershell
python tripdesk.py show Hyderabad   # note the [n] index under a day
python tripdesk.py remove Hyderabad --day 1 --index 2
```

## Currency

`--currency INR` (default), `USD`, `EUR`, `GBP`, `JPY`, `AED`, `SGD`, and others.
Symbols are applied automatically.
