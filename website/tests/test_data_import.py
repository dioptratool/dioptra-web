import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from django.test import override_settings
from openpyxl import Workbook

from website.data_loading.cost_line_items import load_cost_line_items_from_file
from website.data_loading.transaction_templates.base import CANONICAL_TRANSACTION_FIELDS
from website.data_loading.transactions import get_transactions_data_store_count, load_transactions
from website.data_loading.utils import cast_and_handle_numeric_strings
from website.models import Settings
from website.tests.factories import AnalysisFactory, CountryFactory
from website.tests.utils import import_test_transaction_store

test_data_dir = Path(__file__).resolve().parent / "test_data"


def _save_the_children_upload():
    """A one-row Save the Children upload: an ignored header row, positional columns, no currency."""

    Settings.objects.create(transaction_data_template="save_the_children")
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["Grant", "Description", "Budget Line", "Account", "Period", "Amount", "Sector"])
    worksheet.append(
        [
            "9116",  # column_1  grant_code
            "Other nutrition supplies",  # column_2  transaction_description
            "DM - ON14A-Other nutrition",  # column_3  budget_line_description
            "52010",  # column_4  account_code
            "2015-01-01",  # column_5  transaction_date
            "39.88",  # column_6  amount
            "NUT",  # column_7  sector_code
        ]
    )
    upload = BytesIO()
    workbook.save(upload)
    upload.seek(0)
    return upload


def _transaction_upload(**field_values):
    """A one-row transaction upload in the Dioptra default layout."""

    return _transactions_upload(field_values)


def _transactions_upload(*rows):
    """A transaction upload in the Dioptra default layout, one row per dict of field values."""

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(CANONICAL_TRANSACTION_FIELDS)
    for field_values in rows:
        row = {
            "transaction_date": "2015-01-01",
            "country_code": "JO",
            "grant_code": "9116",
            "budget_line_code": "200",
            "account_code": "300",
            "currency_code": "USD",
            "budget_line_description": "Budget line",
            "amount": "123.45",
            **field_values,
        }
        worksheet.append([row.get(field_name, "") for field_name in CANONICAL_TRANSACTION_FIELDS])
    upload = BytesIO()
    workbook.save(upload)
    upload.seek(0)
    return upload


class TestCastAndHandleNumericStrings:
    @pytest.mark.parametrize(
        "value,expected",
        [
            ("100.0", "100"),
            ("2.0", "2"),
            ("2.00", "2"),
            ("100", "100"),
        ],
    )
    def test_whole_numbers_lose_the_decimal_part_excel_adds(self, value, expected):
        assert cast_and_handle_numeric_strings(value) == expected

    @pytest.mark.parametrize("value", ["2.1", "2.09", "2.10", "2.11", "2.12", "4.1", "4.10"])
    def test_codes_with_a_decimal_part_are_kept_as_entered(self, value):
        assert cast_and_handle_numeric_strings(value) == value

    @pytest.mark.parametrize("value", ["1.1.3", "Blank", "2.09 - Program Officer", "Infinity", ""])
    def test_text_that_is_not_a_number_is_kept_as_entered(self, value):
        assert cast_and_handle_numeric_strings(value) == value


@pytest.mark.django_db
class TestBudgetUpload:
    def test_load_data_from_xlsx_file_succeeds(self):
        file_path = test_data_dir / "MC - YDP Budget - Clean Year 1.xlsx"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(AnalysisFactory(), f)
            assert succeeded, result["errors"]

    def test_load_data_from_csv_file_succeeds(self):
        file_path = test_data_dir / "MC - YDP Budget - Clean Year 1.xlsx - Sheet1.csv"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(AnalysisFactory(), f)
            assert succeeded, result["errors"]

    def test_load_data_from_csv_file_with_windows_encoding(self):
        file_path = test_data_dir / "Budget - Shared Costs, ICR Calculators_LL.csv"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(AnalysisFactory(), f)
            assert succeeded, result["errors"]

    def test_load_data_from_csv_file_with_missing_account_code_fails(self):
        file_path = test_data_dir / "MC - YDP Budget - Clean Year 1.xlsx - Sheet1 - MissingAccountCode.csv"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(AnalysisFactory(), f)
            assert not succeeded

    @pytest.mark.parametrize(
        "field,value",
        [
            ("grant_code", "100"),
            ("budget_line_code", "200"),
            ("account_code", "300"),
            ("site_code", "400"),
            ("sector_code", "500"),
            ("budget_line_description", "600"),
        ],
    )
    def test_load_data_from_xlsx_file_numeric_formatting(self, field, value):
        """
        Loading values from excel can be problematic for types.
        Here we are testing that the values come in as strings even if they are numeric on the excel sheet.
        """

        analysis = AnalysisFactory()
        file_path = test_data_dir / "Budget Import with Numeric Values.xlsx"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(analysis, f)
            assert succeeded, result["errors"]
        assert analysis.cost_line_items.count() == 1

        first_item = analysis.cost_line_items.first()

        # Use getattr to fetch the desired field, then compare with the expected value
        assert getattr(first_item, field) == value

    def test_load_data_from_xlsx_file_large_number(self):
        """
        Loading values from excel can be problematic for types.
        This checks to ensure that very large numbers (999999999999998) are read as such and not "1E+15"
        """

        analysis = AnalysisFactory()
        file_path = test_data_dir / "Budget Import with Very Large Number.xlsx"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(analysis, f)
            assert succeeded, result["errors"]
        assert analysis.cost_line_items.count() == 1

        first_item = analysis.cost_line_items.first()
        assert first_item.grant_code == "739465819275036"

    def test_load_data_imports_five_custom_fields(self):
        """
        The 5 columns following the standard budget template columns are imported as
        Budget Custom Field 1-5 (90.6).
        """

        analysis = AnalysisFactory()
        file_path = test_data_dir / "Budget Import with Custom Fields.csv"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(analysis, f)
            assert succeeded, result["errors"]
        assert analysis.cost_line_items.count() == 2

        first, second = analysis.cost_line_items.order_by("budget_line_code")
        assert first.dummy_field_1 == "CC-100"
        assert first.dummy_field_2 == "DFID"
        assert first.dummy_field_3 == "PRJ-7"
        assert first.dummy_field_4 == "Phase 2"
        assert first.dummy_field_5 == "Restricted"

        # Blank custom field cells import as empty strings, not None.
        assert second.dummy_field_1 == "CC-200"
        assert second.dummy_field_2 == ""
        assert second.dummy_field_3 == "PRJ-8"
        assert second.dummy_field_4 == ""
        assert second.dummy_field_5 == ""

    def test_load_data_from_file_without_all_custom_field_columns(self):
        """
        Budget files predating the 5 custom columns still import, leaving the missing
        custom fields empty.
        """

        analysis = AnalysisFactory()
        file_path = test_data_dir / "MC - YDP Budget - Clean Year 1.xlsx - Sheet1.csv"

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(analysis, f)
            assert succeeded, result["errors"]

        first_item = analysis.cost_line_items.first()
        assert first_item.dummy_field_3 == ""
        assert first_item.dummy_field_4 == ""
        assert first_item.dummy_field_5 == ""


@pytest.mark.django_db(databases=["default", "transaction_store"])
class TestTransactionUpload:
    @pytest.fixture
    def _analysis_for_transactions(self):
        return AnalysisFactory(
            start_date=datetime.date(1970, 5, 1),
            end_date=datetime.date(2025, 4, 30),
            grants="9116,GX922,82602992",
        )

    def test_load_data_from_xlsx_file_succeeds(self, _analysis_for_transactions):
        file_path = test_data_dir / "Transactions_default_test_sheet.xlsx"

        with open(file_path, "rb") as f:
            succeeded, result = load_transactions(_analysis_for_transactions, f=f)
            assert succeeded, result["errors"]

    @override_settings(ISO_CURRENCY_CODE="GBP")
    def test_load_data_without_a_currency_uses_the_instance_currency(self, _analysis_for_transactions):
        """An instance configured for a single currency does not need one in the file."""
        succeeded, result = load_transactions(
            _analysis_for_transactions,
            f=_transaction_upload(currency_code=""),
        )

        assert succeeded, result["errors"]
        assert _analysis_for_transactions.transactions.get().currency_code == "GBP"

    @override_settings(ISO_CURRENCY_CODE="GBP")
    def test_load_data_keeps_the_currency_the_file_supplies(self, _analysis_for_transactions):
        succeeded, result = load_transactions(
            _analysis_for_transactions,
            f=_transaction_upload(currency_code="BDT"),
        )

        assert succeeded, result["errors"]
        assert _analysis_for_transactions.transactions.get().currency_code == "BDT"

    @override_settings(ISO_CURRENCY_CODE="none")
    def test_load_data_without_a_currency_fails_without_an_instance_currency(
        self, _analysis_for_transactions
    ):
        succeeded, result = load_transactions(
            _analysis_for_transactions,
            f=_transaction_upload(currency_code=""),
        )

        assert not succeeded
        assert result["errors"] == ["Row 2: currency_code (Column J) (Currency Code) cannot be empty"]

    @override_settings(ISO_CURRENCY_CODE="GBP")
    def test_load_data_from_a_layout_without_a_currency_column(self, _analysis_for_transactions):
        """The Save the Children layout has no currency column, so the instance supplies it."""
        succeeded, result = load_transactions(
            _analysis_for_transactions,
            f=_save_the_children_upload(),
            transaction_template_id="save_the_children",
        )

        assert succeeded, result["errors"]
        assert _analysis_for_transactions.transactions.get().currency_code == "GBP"

    @override_settings(ISO_CURRENCY_CODE="none")
    def test_load_data_from_a_layout_without_a_currency_column_and_no_instance_currency(
        self, _analysis_for_transactions
    ):
        """Nothing can supply a currency here, so the import is not held up for one."""
        succeeded, result = load_transactions(
            _analysis_for_transactions,
            f=_save_the_children_upload(),
            transaction_template_id="save_the_children",
        )

        assert succeeded, result["errors"]
        assert _analysis_for_transactions.transactions.get().currency_code == ""

    @pytest.mark.parametrize(
        "field,value",
        [
            ("grant_code", "100"),
            ("budget_line_code", "200"),
            ("account_code", "300"),
            ("site_code", "400"),
            ("sector_code", "500"),
            ("budget_line_description", "600"),
        ],
    )
    def test_load_data_from_xlsx_file_numeric_formatting(self, field, value):
        """
        Loading values from excel can be problematic for types.
        Here we are testing that the values come in as strings even if they are numeric on the excel sheet.
        """

        analysis = AnalysisFactory(
            start_date=datetime.date(1970, 5, 1),
            end_date=datetime.date(2025, 4, 30),
            grants="100",
        )

        file_path = test_data_dir / "Transaction Import with Numeric Values.xlsx"

        with open(file_path, "rb") as f:
            succeeded, result = load_transactions(analysis, f=f)
            assert succeeded, result["errors"]
        assert analysis.transactions.count() == 1
        first_item = analysis.transactions.first()

        # Use getattr to fetch the desired field, then compare with the expected value
        assert getattr(first_item, field) == value

    def test_budget_line_codes_with_a_decimal_part_become_separate_cost_items(
        self, _analysis_for_transactions
    ):
        """Budget lines 2.09 and 2.10 are different lines, so neither is cut down to "2" and merged."""

        upload = _transactions_upload(
            {"budget_line_code": "2.09", "budget_line_description": "2.09 - Program Officer", "amount": "60"},
            {"budget_line_code": "2.10", "budget_line_description": "2.10 - Program Manager", "amount": "40"},
        )

        succeeded, result = load_transactions(_analysis_for_transactions, f=upload)
        assert succeeded, result["errors"]
        _analysis_for_transactions.create_cost_line_items_from_transactions(result["imported_transactions"])

        cost_line_items = _analysis_for_transactions.cost_line_items.values_list(
            "budget_line_code", "budget_line_description", "total_cost"
        )
        assert sorted(cost_line_items) == [
            ("2.09", "2.09 - Program Officer", Decimal("60.0000")),
            ("2.10", "2.10 - Program Manager", Decimal("40.0000")),
        ]
        transactions = _analysis_for_transactions.transactions.values_list(
            "budget_line_code", "cost_line_item__budget_line_code"
        )
        assert sorted(transactions) == [("2.09", "2.09"), ("2.10", "2.10")]

    def test_a_grant_code_with_a_decimal_part_is_kept_as_entered(self):
        """Grant 12.5 is a different grant from 12, so it is not cut down before it is validated."""

        analysis = AnalysisFactory(
            start_date=datetime.date(1970, 5, 1),
            end_date=datetime.date(2025, 4, 30),
            grants="12.5",
        )

        succeeded, result = load_transactions(analysis, f=_transaction_upload(grant_code="12.5"))

        assert succeeded, result["errors"]
        assert analysis.transactions.get().grant_code == "12.5"

    def test_load_data_from_xlsx_file_large_number(self):
        """
        Loading values from excel can be problematic for types.
        This checks to ensure that very large numbers (999999999999998) are read as such and not "1E+15"
        """

        analysis = AnalysisFactory(
            start_date=datetime.date(1970, 5, 1),
            end_date=datetime.date(2025, 4, 30),
            grants="999999999999998",
        )

        file_path = test_data_dir / "Transaction Import with Very Large Number.xlsx"

        with open(file_path, "rb") as f:
            succeeded, result = load_transactions(analysis, f=f)
            assert succeeded, result["errors"]
        assert analysis.transactions.count() == 1
        first_item = analysis.transactions.first()

        assert first_item.amount_in_source_currency == Decimal("9999999998.0000")
        assert first_item.grant_code == "999999999999998"


@pytest.mark.django_db(databases=["default", "transaction_store"])
class TestTransactionsImportFromDatastore:
    def test_get_transactions_data_store_count(self):
        import_test_transaction_store(
            "dioptra__testing-transaction-store__20200331-1656PM_test_transaction_loading.sql"
        )
        count = get_transactions_data_store_count(
            grant_codes="AB234",
            date_start=datetime.date(2001, 1, 10),
            date_end=datetime.date(2020, 6, 30),
        )
        assert isinstance(count, int)
        assert count > 0

    def test_get_transactions_data_store_count_no_results_for_no_match(self):
        import_test_transaction_store(
            "dioptra__testing-transaction-store__20200331-1656PM_test_transaction_loading.sql"
        )
        count = get_transactions_data_store_count(
            ["fakegrantcode"],
            date_start=datetime.date(2001, 1, 10),
            date_end=datetime.date(2020, 6, 30),
        )
        assert count == 0

    def test_load_transactions_from_data_store(self):
        import_test_transaction_store(
            "dioptra__testing-transaction-store__20200331-1656PM_test_transaction_loading.sql"
        )
        transaction_count = get_transactions_data_store_count(
            "AB234",
            date_start=datetime.date(2001, 1, 10),
            date_end=datetime.date(2020, 6, 30),
        )

        analysis = AnalysisFactory(
            grants="AB234",
            country=CountryFactory(name="Gabon", code="5JO"),
            start_date=datetime.date(2001, 1, 10),
            end_date=datetime.date(2020, 6, 30),
        )
        succeeded, import_run = load_transactions(analysis, from_datastore=True)
        assert succeeded
        assert transaction_count > 0
        assert transaction_count == analysis.transactions.all().count()


class TestFilterZeroCostLineItems:
    """
    Given Budget spreadsheet with 0 dollar cost items.csv  file,
    I can create an analysis: 01-Apr-2000 to 01-Apr-2020, Afghanistan, grant = Unknown
    """

    @pytest.mark.django_db
    def test_load_data_from_xlsx_file(self):
        file_path = test_data_dir / "Budget spreadsheet with 0 dollar cost items.csv"

        analysis = AnalysisFactory(
            country=CountryFactory(name="Afghanistan", code="AF"),
            grants="Unknown",
            start_date=datetime.date(2000, 4, 1),
            end_date=datetime.date(2020, 4, 1),
        )

        with open(file_path, "rb") as f:
            succeeded, result = load_cost_line_items_from_file(analysis, f)
            assert succeeded
            assert result["imported_count"] == 183
