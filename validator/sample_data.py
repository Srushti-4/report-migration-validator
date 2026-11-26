"""Synthetic 'Monthly Sales by Region & Product' report with realistic migration defects.

Legacy = source of truth. Migrated = the same report rebuilt on the new platform,
with four planted problems the validator should find:
  1. West region rows for 2025-06 are missing (date cut-off / filter bug)
  2. East revenue is 18% higher (tax included in the new logic)
  3. South owner names changed case and gained trailing spaces (formatting only)
  4. Two rows for an unreleased product 'F' leaked in (test data)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MONTHS = [f"2025-0{m}" for m in range(1, 7)]
REGIONS = ["North", "South", "East", "West"]
PRODUCTS = ["A", "B", "C", "D", "E"]
OWNERS = {"North": "Asha Rao", "South": "Ravi Kumar", "East": "Meera Shah", "West": "Arjun Nair"}
KEYS = ["month", "region", "product"]


def make_reports(seed: int = 42) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    rows = []
    for month in MONTHS:
        for region in REGIONS:
            for product in PRODUCTS:
                units = int(rng.integers(50, 500))
                price = float(rng.uniform(20, 120))
                revenue = round(units * price, 2)
                rows.append({
                    "month": month, "region": region, "product": product,
                    "units": units, "revenue": revenue,
                    "cost": round(revenue * float(rng.uniform(0.55, 0.8)), 2),
                    "owner": OWNERS[region],
                })
    legacy = pd.DataFrame(rows)

    migrated = legacy.copy()
    migrated = migrated[~((migrated["region"] == "West") & (migrated["month"] == "2025-06"))]
    east = migrated["region"] == "East"
    migrated.loc[east, "revenue"] = (migrated.loc[east, "revenue"] * 1.18).round(2)
    south = migrated["region"] == "South"
    migrated.loc[south, "owner"] = migrated.loc[south, "owner"].str.upper() + "  "
    extra = pd.DataFrame([
        {"month": "2025-06", "region": "North", "product": "F", "units": 10, "revenue": 999.0, "cost": 600.0, "owner": "Asha Rao"},
        {"month": "2025-06", "region": "South", "product": "F", "units": 12, "revenue": 1199.0, "cost": 700.0, "owner": "RAVI KUMAR  "},
    ])
    migrated = pd.concat([migrated, extra], ignore_index=True)
    return legacy, migrated.reset_index(drop=True)


if __name__ == "__main__":
    from pathlib import Path

    out = Path(__file__).resolve().parent.parent / "sample_data"
    out.mkdir(exist_ok=True)
    legacy, migrated = make_reports()
    legacy.to_csv(out / "legacy_sales_report.csv", index=False)
    migrated.to_csv(out / "migrated_sales_report.csv", index=False)
    print(f"Wrote {len(legacy)} legacy and {len(migrated)} migrated rows to {out}")
