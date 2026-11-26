# Report Migration Validation

**Verdict: FAIL** - match rate 45.08% (55 of 122 keys)

- Keys: month, region, product
- Measures (tolerance 0.01): units, revenue, cost
- Legacy rows: 120 | Migrated rows: 117
- Mismatched: 60 | Missing in migrated: 5 | Extra in migrated: 2

## Totals

| Measure | Legacy | Migrated | Difference | % |
|---|---:|---:|---:|---:|
| units | 34,763 | 33,166 | -1,597 | -4.59% |
| revenue | 2,427,064.35 | 2,409,050.71 | -18,013.64 | -0.74% |
| cost | 1,626,205.21 | 1,538,135.59 | -88,069.62 | -5.42% |

## Findings

- **[HIGH] Row count differs** - Legacy has 120 rows, migrated has 117.
- **[HIGH] Rows missing in migrated report** - 5 row(s). Concentrated in month = 2025-06 (5 of 5); region = West (5 of 5) - check filters, joins or date cut-offs for this slice.
- **[HIGH] Column 'revenue' does not match** - 30 row(s) differ. Pattern: migrated is consistently 18.0% higher (x1.18) - looks like a multiplier, e.g. tax, FX or unit conversion. Concentrated in region = East (30 of 30).
- **[MEDIUM] Unexpected extra rows in migrated report** - 2 row(s). Concentrated in month = 2025-06 (2 of 2); product = F (2 of 2) - check filters, joins or date cut-offs for this slice.
- **[MEDIUM] Total 'units' changed** - 34,763.0 -> 33,166.0 (-4.59%).
- **[MEDIUM] Total 'revenue' changed** - 2,427,064.35 -> 2,409,050.71 (-0.74%).
- **[MEDIUM] Total 'cost' changed** - 1,626,205.21 -> 1,538,135.59 (-5.42%).
- **[INFO] Column 'owner' does not match** - 30 row(s) differ. Pattern: only case/whitespace differs - a formatting change, not a data change. Concentrated in region = South (30 of 30).
