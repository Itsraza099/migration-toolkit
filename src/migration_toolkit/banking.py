"""Check bank details with ukbankcheck (Vocalink modulus checking) during the migration.

A row with bank details that fail the modulus check is rejected rather than loaded: a
typo'd account number in the new CRM would only surface later as a failed Direct Debit.
"""

from __future__ import annotations

from dataclasses import dataclass

from ukbankcheck import InvalidFormatError, ModulusTables, Outcome, check, normalise


class BankDetailsError(ValueError):
    """The bank details can't be loaded as they are."""


@dataclass(frozen=True)
class BankResult:
    status: str  # valid | not_checked | foreign_currency | format_only | none
    sort_code: str | None
    account_number: str | None


def check_bank(
    sort_code: str | None, account_number: str | None, tables: ModulusTables | None
) -> BankResult:
    """Validate bank details. ``tables=None`` means only the format can be checked."""
    if not sort_code and not account_number:
        return BankResult("none", None, None)
    if not sort_code or not account_number:
        raise BankDetailsError("bank details: sort code and account number must both be given")
    if len(sort_code) == 5 and sort_code.isdigit():
        raise BankDetailsError(
            "bank details: sort code has 5 digits (a spreadsheet probably removed a leading zero)"
        )
    try:
        details = normalise(sort_code, account_number)
    except InvalidFormatError as exc:
        raise BankDetailsError(f"bank details: {exc}") from exc
    if tables is None:
        return BankResult("format_only", details.sort_code, details.account_number)
    result = check(details.sort_code, details.account_number, tables)
    if result.outcome is Outcome.INVALID:
        raise BankDetailsError("bank details: fail the modulus check (probably a typo)")
    return BankResult(result.outcome.value, details.sort_code, details.account_number)
