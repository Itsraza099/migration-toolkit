import pytest

from migration_toolkit.banking import BankDetailsError, check_bank
from tests.conftest import INVALID, TABLES, VALID


def test_valid_details_are_normalised() -> None:
    r = check_bank("49-92-73", "12345678", TABLES)
    assert (r.status, r.sort_code, r.account_number) == ("valid", "499273", "12345678")


def test_failed_modulus_check_is_rejected() -> None:
    with pytest.raises(BankDetailsError, match="modulus"):
        check_bank(*INVALID, TABLES)


def test_sort_code_with_no_rules_is_loaded_as_not_checked() -> None:
    assert check_bank("11-11-11", "12345678", TABLES).status == "not_checked"


def test_blank_details_are_allowed_but_half_details_are_not() -> None:
    assert check_bank(None, None, TABLES).status == "none"
    with pytest.raises(BankDetailsError, match="both"):
        check_bank(VALID[0], None, TABLES)


def test_excel_damaged_sort_code_gets_a_specific_reason() -> None:
    with pytest.raises(BankDetailsError, match="leading zero"):
        check_bank("16674", "12345678", TABLES)


def test_without_tables_only_the_format_is_checked() -> None:
    assert check_bank(*INVALID, None).status == "format_only"
    with pytest.raises(BankDetailsError):
        check_bank("123", "12345678", None)
