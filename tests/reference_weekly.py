"""Independent, standard-library oracle for the two reviewed synthetic fixtures."""

import csv
from datetime import date
from fractions import Fraction
from pathlib import Path


def reference_totals(path: Path, start: date, end: date) -> dict:
    with path.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    period = [row for row in rows if start <= date.fromisoformat(row["order_date"]) < end]
    paid = [row for row in period if row["status"] == "paid"]
    amounts = [int(row["amount"]) for row in paid if row["amount"] != ""]
    total = sum(amounts) if amounts else None
    by_channel = {}
    for row in paid:
        if row["amount"] != "":
            channel = row["channel"]
            by_channel[channel] = by_channel.get(channel, 0) + int(row["amount"])
    return {
        "period_rows": len(period), "paid_rows": len(paid), "valid_amounts": len(amounts),
        "missing_amounts": len(paid) - len(amounts), "total_cents": total,
        "mean_cents": Fraction(total, len(amounts)) if amounts else None, "by_channel": by_channel,
    }
