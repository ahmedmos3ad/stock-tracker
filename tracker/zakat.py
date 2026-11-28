"""Zakat al-Mal calculator and Ramadan-to-Ramadan (Hijri lunar year) cycle helpers.

Follows the official Egyptian standard (Al-Azhar / Dar al-Ifta al-Misriyyah) together with the
full-market-value equity rule chosen by the user:

- **Hawl (Cycle)** : 1st of Ramadan to 1st of Ramadan (Hijri lunar year -> exact **2.5%** rate).
- **Nisab**        : **85 grams of 21K gold** in EGP (Dar al-Ifta & Al-Azhar Bait al-Zakat standard).
- **Equities**     : 100% of market value on EGX stocks/funds and vested US/employer stock (``PCOR``,
                     regardless of temporary corporate blackout windows; unvested grants are excluded).
- **Cash / MMFs / CDs / FX / Gold** : 100% of current value in EGP (gold valued at pure 21K/24K spot;
                     optional exemption set for personal-use jewelry if ever tracked).
- **Debts**        : Immediate short-term debts (e.g. credit-card statement balance) deducted in full;
                     long-term installment loans deduct only due installment(s) (default 1 month).

Pure Python, free of Streamlit so every rule is unit-tested directly.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Iterable, Mapping, Optional

from .networth import (
    CAT_CASH,
    CAT_CD,
    CAT_FUND,
    CAT_FX,
    CAT_GOLD,
    CAT_LIABILITY,
    CAT_US_STOCK,
    NetWorthItem,
    effective_fx_rate,
    effective_gold_prices,
    item_currency,
    item_native_value,
    item_value_egp,
)
from .portfolio import Position

ZAKAT_RATE = 0.025              # 1 / 40 (2.5%) for a Hijri lunar year (Ramadan -> Ramadan)
NISAB_GOLD_GRAMS_21K = 85.0     # Official Dar al-Ifta al-Misriyyah standard (85g of 21K gold)
MEAN_HIJRI_YEAR_DAYS = 354.36707

ZAKAT_CATEGORIES: tuple[str, ...] = (
    "Family & Relatives",
    "Poor & Needy",
    "Medical Aid",
    "Food & Ramadan Boxes",
    "Debt Relief",
    "Education",
    "Charity Organization",
    "General",
)

# Astronomical / Umm al-Qura Gregorian dates for 1st of Ramadan (1445 AH – 1458 AH).
# Users can also override any year by ±1–2 days in settings to match local Egyptian moon sighting.
_RAMADAN_1_TABLE: dict[int, date] = {
    1445: date(2024, 3, 11),
    1446: date(2025, 3, 1),
    1447: date(2026, 2, 18),
    1448: date(2027, 2, 8),
    1449: date(2028, 1, 28),
    1450: date(2029, 1, 16),
    1451: date(2030, 1, 5),
    1452: date(2030, 12, 26),  # Two Ramadans fall in Gregorian year 2030 (1451 & 1452 AH)
    1453: date(2031, 12, 15),
    1454: date(2032, 12, 4),
    1455: date(2033, 11, 23),
    1456: date(2034, 11, 12),
    1457: date(2035, 11, 2),
    1458: date(2036, 10, 21),
}

SETTING_RAMADAN_OVERRIDES = "zakat_ramadan_dates"
SETTING_EXEMPT_GOLD_IDS = "zakat_exempt_gold_ids"
SETTING_INSTALLMENT_MONTHS = "zakat_installment_months"


def load_ramadan_overrides(raw: Optional[str]) -> dict[int, str]:
    """Parse ``{hijri_year: 'YYYY-MM-DD'}`` moon-sighting overrides from settings JSON."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[int, str] = {}
    for k, v in data.items():
        try:
            hy = int(k)
            iso = str(v)[:10]
            date.fromisoformat(iso)
            out[hy] = iso
        except (TypeError, ValueError):
            continue
    return out


def load_int_id_set(raw: Optional[str]) -> set[int]:
    if not raw:
        return set()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(data, list):
        return set()
    out: set[int] = set()
    for x in data:
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            continue
    return out


def ramadan_1_date(hijri_year: int, overrides: Optional[Mapping[int, str]] = None) -> date:
    """Gregorian date of **1st of Ramadan** for ``hijri_year`` (e.g. 1448 -> 2027-02-08)."""
    hy = int(hijri_year)
    if overrides and hy in overrides:
        try:
            return date.fromisoformat(str(overrides[hy])[:10])
        except ValueError:
            pass
    if hy in _RAMADAN_1_TABLE:
        return _RAMADAN_1_TABLE[hy]
    anchor_hy = 1448
    anchor_dt = _RAMADAN_1_TABLE[anchor_hy]
    delta_days = round((hy - anchor_hy) * MEAN_HIJRI_YEAR_DAYS)
    return anchor_dt + timedelta(days=delta_days)


def cycle_window(hijri_year: int, overrides: Optional[Mapping[int, str]] = None) -> tuple[date, date]:
    """``(start_date, due_date)`` for the Hawl ending on ``1 Ramadan <hijri_year>``."""
    return ramadan_1_date(int(hijri_year) - 1, overrides), ramadan_1_date(int(hijri_year), overrides)


def active_cycle_hijri(today: date, overrides: Optional[Mapping[int, str]] = None) -> int:
    """Hijri year whose 1st-of-Ramadan Zakat cycle is currently active on ``today``.

    Before 1st of Ramadan ``H``, cycle ``H`` is accumulating/receiving advance payments. Throughout
    the 30 days of Ramadan ``H`` (``due_date`` .. ``due_date + 29``), cycle ``H`` remains the active
    cycle so the user lands directly on that Ramadan's assessment & distribution ledger; starting
    1st of Shawwal (``due_date + 30``), the default cycle advances to ``H + 1``.
    """
    approx = 1448 + round((today - _RAMADAN_1_TABLE[1448]).days / MEAN_HIJRI_YEAR_DAYS)
    for hy in range(approx - 3, approx + 5):
        due = ramadan_1_date(hy, overrides)
        if due + timedelta(days=29) >= today:
            return hy
    return approx


def cycle_label(hijri_year: int, overrides: Optional[Mapping[int, str]] = None) -> str:
    """Human-readable cycle title, e.g. ``1448 AH · Ramadan 1447 → 1 Ramadan 1448 (08 Feb 2027)``."""
    hy = int(hijri_year)
    _, due = cycle_window(hy, overrides)
    return f"{hy} AH · Ramadan {hy - 1} → 1 Ramadan {hy} ({due.strftime('%d %b %Y')})"


def compute_zakat(
    positions: Iterable[Position],
    fund_symbols: set[str],
    items: Iterable[NetWorthItem],
    price_24k: float,
    price_21k: float,
    usd_egp_rate: float,
    exempt_gold_ids: Iterable[int] = (),
    installment_months: int = 1,
) -> dict:
    """Compute exact Zakat al-Mal across all portfolio & net-worth holdings.

    Returns a dict with ``nisab_egp``, ``gross_zakatable_egp``, ``deductible_debt_egp``,
    ``net_zakatable_egp``, ``above_nisab``, ``zakat_due_egp``, ``slices``, and ``rows``.
    """
    p24, p21 = effective_gold_prices(price_24k, price_21k)
    usd_r = max(float(usd_egp_rate or 0.0), 0.0)
    exempt_ids = {int(x) for x in exempt_gold_ids}
    inst_months = max(int(installment_months or 1), 1)

    nisab_ready = p21 > 0
    nisab_egp = round(NISAB_GOLD_GRAMS_21K * p21, 2) if nisab_ready else 0.0

    rows: list[dict] = []
    bucket_totals: dict[str, float] = {
        "stocks": 0.0,
        "us_stocks": 0.0,
        "funds": 0.0,
        "cd_cash": 0.0,
        "gold": 0.0,
        "fx": 0.0,
    }

    # 1. EGX Stocks & Equity/Money Funds in the portfolio ledger (100% market value).
    for p in sorted(positions, key=lambda x: x.symbol):
        if p.quantity <= 0:
            continue
        val = float(p.market_value if p.market_value is not None else p.cost_basis_remaining)
        if val <= 0:
            continue
        is_f = p.symbol in fund_symbols
        px_txt = f"{p.current_price:,.2f} EGP" if p.current_price is not None else f"avg {p.broker_avg:,.2f} EGP"
        bucket_totals["stocks"] += val
        rows.append(
            {
                "bucket": "stocks",
                "category": "EGX Fund" if is_f else "EGX Stock",
                "name": p.symbol,
                "details": f"{p.quantity:,} {'units' if is_f else 'shares'} @ {px_txt}",
                "value_egp": round(val, 2),
                "zakatable_egp": round(val, 2),
                "rule": "100% market value (2.5%)",
            }
        )

    # 2. Net-worth items (US stock, Mutual funds, CDs/cash, Gold, FX, and Deductible Debts).
    deductible_debt_egp = 0.0
    debt_rows: list[dict] = []

    for it in items:
        if it.quantity <= 0:
            continue
        ccy = item_currency(it)
        eff_fx = effective_fx_rate(it, usd_r)
        val_egp = float(item_value_egp(it, p24, p21, usd_r))

        if it.category == CAT_LIABILITY:
            if it.monthly_amount > 0 and eff_fx > 0:
                due_cap = it.monthly_amount * eff_fx * inst_months
                ded_egp = min(val_egp, due_cap)
                rule = f"Due installment ({inst_months} mo)"
            else:
                ded_egp = val_egp
                rule = "100% immediate debt deducted"
            deductible_debt_egp += ded_egp
            debt_rows.append(
                {
                    "bucket": "debt",
                    "category": "Liability (Deducted)",
                    "name": it.name,
                    "details": f"{item_native_value(it):,.2f} {ccy}",
                    "value_egp": round(-val_egp, 2),
                    "zakatable_egp": round(-ded_egp, 2),
                    "rule": rule,
                }
            )
            continue

        if it.category == CAT_GOLD:
            total_g = it.quantity * it.grams
            is_exempt = it.id in exempt_ids
            zak_val = 0.0 if is_exempt else val_egp
            bucket_totals["gold"] += zak_val
            rows.append(
                {
                    "bucket": "gold",
                    "category": "Gold",
                    "name": it.name,
                    "details": f"{it.quantity:g} × {it.grams:g}g ({total_g:g}g · {it.karat}K)",
                    "value_egp": round(val_egp, 2),
                    "zakatable_egp": round(zak_val, 2),
                    "rule": "Exempt (personal jewelry)" if is_exempt else f"100% {it.karat}K spot value (2.5%)",
                }
            )
            continue

        if it.category == CAT_US_STOCK:
            native = item_native_value(it)
            bucket_totals["us_stocks"] += val_egp
            rows.append(
                {
                    "bucket": "us_stocks",
                    "category": "US / Employer Stock",
                    "name": it.name,
                    "details": f"{it.quantity:g} sh @ ${it.unit_value:,.2f} (${native:,.2f} · {eff_fx:,.2f} EGP/USD)",
                    "value_egp": round(val_egp, 2),
                    "zakatable_egp": round(val_egp, 2),
                    "rule": "100% vested value (2.5%)",
                }
            )
        elif it.category == CAT_FUND:
            native = item_native_value(it)
            bucket_totals["funds"] += val_egp
            rows.append(
                {
                    "bucket": "funds",
                    "category": "Mutual Fund / MMF",
                    "name": it.name,
                    "details": f"{native:,.2f} {ccy}" + (f" @ {eff_fx:,.2f}" if ccy != "EGP" else ""),
                    "value_egp": round(val_egp, 2),
                    "zakatable_egp": round(val_egp, 2),
                    "rule": "100% balance (2.5%)",
                }
            )
        elif it.category in (CAT_CD, CAT_CASH):
            native = item_native_value(it)
            bucket_totals["cd_cash"] += val_egp
            lbl = "Bank CD" if it.category == CAT_CD else "Cash"
            rows.append(
                {
                    "bucket": "cd_cash",
                    "category": lbl,
                    "name": it.name,
                    "details": f"{native:,.2f} {ccy}" + (f" @ {eff_fx:,.2f}" if ccy != "EGP" else ""),
                    "value_egp": round(val_egp, 2),
                    "zakatable_egp": round(val_egp, 2),
                    "rule": "100% principal/balance (2.5%)",
                }
            )
        elif it.category == CAT_FX:
            native = item_native_value(it)
            bucket_totals["fx"] += val_egp
            rows.append(
                {
                    "bucket": "fx",
                    "category": "Foreign Currency",
                    "name": it.name,
                    "details": f"{native:,.2f} {ccy} @ {eff_fx:,.2f}",
                    "value_egp": round(val_egp, 2),
                    "zakatable_egp": round(val_egp, 2),
                    "rule": "100% cash value (2.5%)",
                }
            )

    gross_zakatable_egp = round(sum(bucket_totals.values()), 2)
    deductible_debt_egp = round(deductible_debt_egp, 2)
    net_zakatable_egp = round(max(gross_zakatable_egp - deductible_debt_egp, 0.0), 2)
    above_nisab = (net_zakatable_egp >= nisab_egp) if nisab_ready else (net_zakatable_egp > 0)

    # Each positive row shows its 2.5% contribution (before debt offset); net total applies debt offset.
    for r in rows:
        r["zakat_egp"] = round(r["zakatable_egp"] * ZAKAT_RATE, 2) if above_nisab else 0.0
    for dr in debt_rows:
        dr["zakat_egp"] = round(dr["zakatable_egp"] * ZAKAT_RATE, 2) if above_nisab else 0.0

    all_rows = rows + debt_rows
    zakat_due_egp = round(net_zakatable_egp * ZAKAT_RATE, 2) if above_nisab else 0.0

    slice_defs = [
        ("stocks", "EGX Equities (Stocks & Funds)"),
        ("us_stocks", "US / Employer Stock"),
        ("funds", "Mutual Funds & MMFs"),
        ("cd_cash", "CDs & Cash"),
        ("gold", "Gold (21K / 24K)"),
        ("fx", "Foreign Currency (Cash)"),
    ]
    denom = gross_zakatable_egp if gross_zakatable_egp > 0 else 1.0
    slices = [
        {
            "key": k,
            "label": label,
            "zakatable_egp": round(bucket_totals[k], 2),
            "share_pct": (bucket_totals[k] / denom * 100.0) if gross_zakatable_egp > 0 else 0.0,
            "zakat_egp": round(bucket_totals[k] * ZAKAT_RATE, 2) if above_nisab else 0.0,
        }
        for k, label in slice_defs
        if bucket_totals[k] > 0
    ]
    if deductible_debt_egp > 0:
        slices.append(
            {
                "key": "debt",
                "label": "Less: Deductible Short-Term Debts",
                "zakatable_egp": round(-deductible_debt_egp, 2),
                "share_pct": 0.0,
                "zakat_egp": round(-deductible_debt_egp * ZAKAT_RATE, 2) if above_nisab else 0.0,
            }
        )

    return {
        "nisab_ready": nisab_ready,
        "nisab_egp": nisab_egp,
        "nisab_grams_21k": NISAB_GOLD_GRAMS_21K,
        "gold_21k_price": p21,
        "gold_24k_price": p24,
        "usd_egp_rate": usd_r,
        "gross_zakatable_egp": gross_zakatable_egp,
        "deductible_debt_egp": deductible_debt_egp,
        "net_zakatable_egp": net_zakatable_egp,
        "nisab_multiple": (net_zakatable_egp / nisab_egp) if nisab_egp > 0 else None,
        "above_nisab": above_nisab,
        "rate": ZAKAT_RATE,
        "zakat_due_egp": zakat_due_egp,
        "zakat_due_usd": round(zakat_due_egp / usd_r, 2) if usd_r > 0 else None,
        "slices": slices,
        "rows": all_rows,
    }


def summarize_payments(
    zakat_due_egp: float,
    payments: Iterable[Mapping],
    today: date,
    due_date: date,
) -> dict:
    """Aggregate logged Zakat payments against a cycle's ``zakat_due_egp`` obligation."""
    due = max(float(zakat_due_egp or 0.0), 0.0)
    pay_list = list(payments)
    paid_egp = round(sum(float(p.get("amount_egp") or 0.0) for p in pay_list), 2)
    remaining_egp = round(max(due - paid_egp, 0.0), 2)
    surplus_egp = round(max(paid_egp - due, 0.0), 2)

    if due > 0:
        progress_pct = min(paid_egp / due * 100.0, 100.0)
    else:
        progress_pct = 100.0 if paid_egp > 0 else 0.0

    days_to_ramadan = (due_date - today).days
    if days_to_ramadan > 0 and remaining_egp > 0:
        months_left = max(days_to_ramadan / 30.4375, 1.0)
        monthly_pace_egp = round(remaining_egp / months_left, 2)
    else:
        monthly_pace_egp = 0.0

    cat_totals: dict[str, list[float]] = {}
    for p in pay_list:
        cat = str(p.get("category") or "General").strip() or "General"
        amt = float(p.get("amount_egp") or 0.0)
        entry = cat_totals.setdefault(cat, [0.0, 0.0])
        entry[0] += amt
        entry[1] += 1

    denom = paid_egp if paid_egp > 0 else 1.0
    by_category = [
        {
            "category": cat,
            "amount_egp": round(vals[0], 2),
            "count": int(vals[1]),
            "share_pct": (vals[0] / denom * 100.0) if paid_egp > 0 else 0.0,
        }
        for cat, vals in sorted(cat_totals.items(), key=lambda kv: -kv[1][0])
    ]

    return {
        "zakat_due_egp": round(due, 2),
        "paid_egp": paid_egp,
        "remaining_egp": remaining_egp,
        "surplus_egp": surplus_egp,
        "progress_pct": progress_pct,
        "payment_count": len(pay_list),
        "days_to_ramadan": days_to_ramadan,
        "monthly_pace_egp": monthly_pace_egp,
        "by_category": by_category,
    }
