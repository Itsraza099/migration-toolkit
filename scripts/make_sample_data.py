"""Generate the sample data in samples/ (committed, so nobody needs to run this).

Two files describe the migration:

- target_customers.csv: customers already in the *new* CRM (signed up after the switch
  started). The legacy export overlaps with these.
- legacy_customers.csv: the export from the old CRM, with the mess real exports have:
  name variants ("Ltd" vs "Limited", typos, odd spacing), the same company entered twice,
  bank details that fail the modulus check, sort codes Excel stripped a zero from, money
  written as "£1,200.00", invalid emails, missing names.

Valid bank details really are valid: they're generated against Vocalink's tables, so this
script needs them downloaded (`python -m ukbankcheck download`). The CSVs themselves hold
only made-up numbers, not Vocalink data.

Deterministic: the same seed always writes the same files.
"""

from __future__ import annotations

import csv
import random
from pathlib import Path

from ukbankcheck import ModulusTables, Outcome, check, load_tables

ROOT = Path(__file__).resolve().parents[1]
SEED = 7

FIRST = [
    "Acme",
    "Bluebell",
    "Brightwater",
    "Cobalt",
    "Copperfield",
    "Dovetail",
    "Elm",
    "Fernhill",
    "Foxglove",
    "Granite",
    "Harbour",
    "Hawthorn",
    "Ironbridge",
    "Juniper",
    "Kestrel",
    "Lantern",
    "Larkspur",
    "Meadow",
    "Northwind",
    "Oakridge",
    "Orchard",
    "Pemberton",
    "Quayside",
    "Redwood",
    "Riverside",
    "Saffron",
    "Silverline",
    "Thistle",
    "Underwood",
    "Valley",
    "Westbrook",
    "Willow",
]
SECOND = [
    "Analytics",
    "Bakery",
    "Builders",
    "Consulting",
    "Dental",
    "Design",
    "Engineering",
    "Florist",
    "Foods",
    "Freight",
    "Health",
    "Joinery",
    "Labs",
    "Legal",
    "Logistics",
    "Media",
    "Motors",
    "Print",
    "Software",
    "Studio",
    "Systems",
    "Travel",
    "Ventures",
    "Works",
]
SUFFIX = ["Ltd", "Limited", "& Co", "Group", ""]
# Sort code ranges with one simple rule each (no exceptions), so generating valid
# accounts is quick. Plus 99xxxx, which has no modulus rules at all.
SORT_CODE_RANGES = [
    ("010004", "016715"),
    ("040400", "041311"),
    ("089000", "089999"),
    ("100000", "101099"),
    ("200000", "200002"),
    ("400000", "400193"),
]


def valid_bank(rng: random.Random, tables: ModulusTables) -> tuple[str, str]:
    lo, hi = rng.choice(SORT_CODE_RANGES)
    sort_code = f"{rng.randint(int(lo), int(hi)):06d}"
    while True:
        account = f"{rng.randint(0, 99_999_999):08d}"
        if check(sort_code, account, tables).outcome is Outcome.VALID:
            return sort_code, account


def fmt_sort_code(sc: str, rng: random.Random) -> str:
    return rng.choice([f"{sc[:2]}-{sc[2:4]}-{sc[4:]}", sc, f"{sc[:2]} {sc[2:4]} {sc[4:]}"])


def variant(name: str, rng: random.Random) -> str:
    """How the same company might have been typed into a different system."""
    roll = rng.random()
    if roll < 0.25:
        return name
    if roll < 0.45:
        return name.upper() if rng.random() < 0.5 else f"  {name.lower()} "
    if roll < 0.7 and ("Ltd" in name or "Limited" in name):
        return name.replace("Ltd", "Limited") if "Ltd" in name else name.replace("Limited", "Ltd")
    if roll < 0.85:  # one-character typo
        i = rng.randrange(1, len(name) - 1)
        return name[:i] + name[i + 1] + name[i] + name[i + 2 :]
    return name.replace(" ", "  ", 1)


def email_for(name: str) -> str:
    slug = "".join(c for c in name.lower() if c.isalnum())[:18]
    return f"accounts@{slug}.example"


def money(value: int, rng: random.Random) -> str:
    return rng.choice([str(value), f"{value:,.2f}", f"£{value:,}", f"{value}.00"])


def main() -> None:
    rng = random.Random(SEED)
    tables = load_tables()

    names: list[str] = []
    while len(names) < 300:
        name = " ".join(p for p in (rng.choice(FIRST), rng.choice(SECOND), rng.choice(SUFFIX)) if p)
        if name not in names:
            names.append(name)

    target_names, legacy_only = names[:90], names[90:]
    target_rows = []
    for name in target_names:
        sc, acc = valid_bank(rng, tables)
        target_rows.append(
            {
                "company_name": name,
                "email": email_for(name),
                "sort_code": sc,
                "account_number": acc,
                "annual_value": rng.randrange(600, 60_000, 50),
            }
        )

    # 60 legacy records are companies already in the new CRM; the rest are legacy-only.
    legacy_companies = [(n, True) for n in rng.sample(target_names, 60)] + [
        (n, False) for n in legacy_only
    ]
    rng.shuffle(legacy_companies)
    # 15 companies were entered twice in the old system.
    duplicates = rng.sample(legacy_companies, 15)

    legacy_rows = []
    cust_id = 10_000
    for name, in_target in legacy_companies + duplicates:
        cust_id += rng.randint(1, 9)
        sc, acc = valid_bank(rng, tables)
        bank_roll = rng.random()
        if bank_roll < 0.08:  # typo: one digit changed, which (almost always) fails the check
            i = rng.randrange(8)
            acc = acc[:i] + str((int(acc[i]) + rng.randint(1, 9)) % 10) + acc[i + 1 :]
        elif bank_roll < 0.13 and sc.startswith("0"):  # Excel stripped the leading zero
            sc = sc[1:]
        elif bank_roll < 0.25:
            sc, acc = "", ""
        elif bank_roll < 0.30:  # a sort code with no modulus rules
            sc = f"99{rng.randint(0, 9999):04d}"

        email = (
            email_for(name)
            if (in_target and rng.random() < 0.5)
            else f"hello@{email_for(name).split('@')[1]}"
        )
        email_roll = rng.random()
        if email_roll < 0.03:
            email = email.replace("@", " at ")
        elif email_roll < 0.08:
            email = ""
        elif email_roll < 0.2:
            email = email.upper()

        value_roll = rng.random()
        annual = (
            ""
            if value_roll < 0.05
            else "n/a"
            if value_roll < 0.07
            else money(rng.randrange(600, 60_000, 50), rng)
        )

        legacy_rows.append(
            {
                "CustID": str(cust_id),
                "Company Name": "" if rng.random() < 0.02 else variant(name, rng),
                "Contact Email": email,
                "Sort Code": fmt_sort_code(sc, rng) if len(sc) == 6 else sc,
                "Account No": acc,
                "Annual Value": annual,
            }
        )

    samples = ROOT / "samples"
    with (samples / "target_customers.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(target_rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(target_rows)
    with (samples / "legacy_customers.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(legacy_rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(legacy_rows)
    print(f"{len(target_rows)} target customers, {len(legacy_rows)} legacy rows")


if __name__ == "__main__":
    main()
