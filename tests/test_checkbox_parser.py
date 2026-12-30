from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from income_book_automation.parsers.checkbox import (
    InvalidCheckboxRowError,
    MissingCheckboxColumnError,
    parse_checkbox_file,
    parse_checkbox_row,
)

COLUMN_COUNT = 29
COLUMN_INDEXES = {
    "opened_at": 1,
    "payment_methods": 18,
    "received": 19,
    "refunded": 20,
}


def _make_checkbox_headers() -> list[object]:
    headers: list[object] = [None] * COLUMN_COUNT
    headers[1] = "Дата відкриття"
    headers[18] = "Форми оплати (назви оплат)"
    headers[19] = "Одержано по оплатам"
    headers[20] = "Видано по оплатам"
    headers[25] = "Виручка безготівка"
    headers[26] = "Повернення безготівка"
    headers[27] = "Виручка готівка"
    headers[28] = "Повернення готівка"
    return headers


def _excel_datetime(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
) -> datetime:
    # Excel stores timestamps without timezone information.
    return datetime(year, month, day, hour, minute)  # noqa: DTZ001


def _make_checkbox_row(
    opened_at: datetime | None,
    *,
    card_revenue: object,
    card_refund: object,
    cash_revenue: object,
    cash_refund: object,
) -> tuple[object, ...]:
    row: list[object] = [None] * COLUMN_COUNT
    row[1] = opened_at
    row[18] = "Картка / Готівка"
    row[19] = f"{card_revenue} / {cash_revenue}"
    row[20] = f"{card_refund} / {cash_refund}"
    row[25] = card_revenue
    row[26] = card_refund
    row[27] = cash_revenue
    row[28] = cash_refund
    return tuple(row)


def test_parse_checkbox_row_maps_values_and_calculates_net() -> None:
    row = _make_checkbox_row(
        _excel_datetime(2026, 6, 18, 8, 49),
        card_revenue=37331,
        card_refund=844,
        cash_revenue=1000,
        cash_refund=100,
    )

    record = parse_checkbox_row(
        row,
        COLUMN_INDEXES,
        Path("test-checkbox.xlsx"),
        2,
    )

    assert record.date == date(2026, 6, 18)
    assert record.card_net == Decimal(36487)
    assert record.cash_net == Decimal(900)
    assert record.total_net == Decimal(37387)


def test_parse_checkbox_row_accepts_explicit_zero_amounts() -> None:
    row = _make_checkbox_row(
        _excel_datetime(2026, 6, 19, 9, 0),
        card_revenue=0,
        card_refund="0.00",
        cash_revenue=Decimal("0.00"),
        cash_refund=0.0,
    )

    record = parse_checkbox_row(
        row,
        COLUMN_INDEXES,
        Path("test-checkbox.xlsx"),
        2,
    )

    assert record.card_revenue == Decimal(0)
    assert record.card_refund == Decimal(0)
    assert record.cash_revenue == Decimal(0)
    assert record.cash_refund == Decimal(0)
    assert record.total_net == Decimal(0)


def test_parse_checkbox_row_accepts_refund_equal_to_revenue() -> None:
    row = _make_checkbox_row(
        _excel_datetime(2026, 6, 19, 9, 0),
        card_revenue=100,
        card_refund=100,
        cash_revenue=50,
        cash_refund=50,
    )

    record = parse_checkbox_row(
        row,
        COLUMN_INDEXES,
        Path("test-checkbox.xlsx"),
        2,
    )

    assert record.card_net == Decimal(0)
    assert record.cash_net == Decimal(0)
    assert record.total_net == Decimal(0)


@pytest.mark.parametrize(
    ("overrides", "expected_card_net", "expected_cash_net"),
    [
        (
            {"card_revenue": 100, "card_refund": 101},
            Decimal(-1),
            Decimal(50),
        ),
        (
            {"cash_revenue": 50, "cash_refund": 51},
            Decimal(100),
            Decimal(-1),
        ),
    ],
)
def test_parse_checkbox_row_accepts_refund_greater_than_revenue(
    overrides: dict[str, object],
    expected_card_net: Decimal,
    expected_cash_net: Decimal,
) -> None:
    values: dict[str, object] = {
        "card_revenue": 100,
        "card_refund": 0,
        "cash_revenue": 50,
        "cash_refund": 0,
    }
    values.update(overrides)

    row = _make_checkbox_row(
        _excel_datetime(2026, 6, 19, 9, 0),
        card_revenue=values["card_revenue"],
        card_refund=values["card_refund"],
        cash_revenue=values["cash_revenue"],
        cash_refund=values["cash_refund"],
    )

    record = parse_checkbox_row(
        row,
        COLUMN_INDEXES,
        Path("test-checkbox.xlsx"),
        7,
    )

    assert record.card_net == expected_card_net
    assert record.cash_net == expected_cash_net


@pytest.mark.parametrize(
    ("column_key", "column_name", "missing_value"),
    [
        ("received", "Одержано по оплатам", None),
        ("received", "Одержано по оплатам", "   "),
        ("refunded", "Видано по оплатам", None),
        ("refunded", "Видано по оплатам", ""),
        ("payment_methods", "Форми оплати (назви оплат)", None),
        ("payment_methods", "Форми оплати (назви оплат)", "\t"),
    ],
)
def test_parse_checkbox_row_rejects_each_missing_amount(
    column_key: str,
    column_name: str,
    missing_value: object,
) -> None:
    row = list(
        _make_checkbox_row(
            _excel_datetime(2026, 6, 19, 9, 0),
            card_revenue=100,
            card_refund=0,
            cash_revenue=50,
            cash_refund=0,
        )
    )
    row[COLUMN_INDEXES[column_key]] = missing_value

    with pytest.raises(
        InvalidCheckboxRowError,
        match="required value is missing",
    ) as error_info:
        parse_checkbox_row(
            tuple(row),
            COLUMN_INDEXES,
            Path("test-checkbox.xlsx"),
            7,
        )
    assert f"column '{column_name}'" in str(error_info.value)


def test_parse_checkbox_row_rejects_missing_date() -> None:
    row = _make_checkbox_row(
        None,
        card_revenue=100,
        card_refund=0,
        cash_revenue=50,
        cash_refund=0,
    )

    with pytest.raises(
        InvalidCheckboxRowError,
        match="column 'Дата відкриття': required value is missing",
    ):
        parse_checkbox_row(
            row,
            COLUMN_INDEXES,
            Path("test-checkbox.xlsx"),
            7,
        )


def test_parse_checkbox_file_reads_rows_and_skips_empty_date(
    tmp_path: Path,
) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(_make_checkbox_headers())
    worksheet.append(
        list(
            _make_checkbox_row(
                _excel_datetime(2026, 6, 1, 8, 0),
                card_revenue=1000,
                card_refund=100,
                cash_revenue=200,
                cash_refund=50,
            )
        )
    )
    worksheet.append([None] * COLUMN_COUNT)
    worksheet.append(
        list(
            _make_checkbox_row(
                _excel_datetime(2026, 6, 2, 8, 0),
                card_revenue=2000,
                card_refund=0,
                cash_revenue=300,
                cash_refund=0,
            )
        )
    )

    source_path = tmp_path / "checkbox.xlsx"
    workbook.save(source_path)
    workbook.close()

    records = parse_checkbox_file(source_path)

    assert len(records) == 2
    assert records[0].date == date(2026, 6, 1)
    assert records[0].total_net == Decimal(1050)
    assert records[1].date == date(2026, 6, 2)
    assert records[1].total_net == Decimal(2300)


def test_parse_checkbox_file_rejects_undated_row_with_amounts(
    tmp_path: Path,
) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(_make_checkbox_headers())
    worksheet.append(
        list(
            _make_checkbox_row(
                None,
                card_revenue=100,
                card_refund=0,
                cash_revenue=50,
                cash_refund=0,
            )
        )
    )

    source_path = tmp_path / "undated-checkbox-row.xlsx"
    workbook.save(source_path)
    workbook.close()

    with pytest.raises(
        InvalidCheckboxRowError,
        match="row 2, column 'Дата відкриття': required value is missing",
    ):
        parse_checkbox_file(source_path)


def test_parse_checkbox_file_finds_reordered_columns(tmp_path: Path) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(
        [
            "Видано по оплатам",
            "Дата відкриття",
            "Одержано по оплатам",
            "Форми оплати (назви оплат)",
        ]
    )
    worksheet.append(
        [
            "50 / 100",
            _excel_datetime(2026, 6, 18, 8, 49),
            "500 / 1000",
            "Готівка / Картка",
        ]
    )

    source_path = tmp_path / "reordered-checkbox.xlsx"
    workbook.save(source_path)
    workbook.close()

    records = parse_checkbox_file(source_path)

    assert len(records) == 1
    assert records[0].date == date(2026, 6, 18)
    assert records[0].card_net == Decimal(900)
    assert records[0].cash_net == Decimal(450)
    assert records[0].total_net == Decimal(1350)


def test_parse_checkbox_file_rejects_formula_without_cached_result(
    tmp_path: Path,
) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(_make_checkbox_headers())

    row = list(
        _make_checkbox_row(
            _excel_datetime(2026, 6, 18, 8, 49),
            card_revenue=1000,
            card_refund=100,
            cash_revenue=500,
            cash_refund=50,
        )
    )
    row[COLUMN_INDEXES["received"]] = "=500+500"
    worksheet.append(row)

    source_path = tmp_path / "formula-without-cache-checkbox.xlsx"
    workbook.save(source_path)
    workbook.close()

    with pytest.raises(
        InvalidCheckboxRowError,
        match=("row 2, column 'Одержано по оплатам': formula has no cached result"),
    ):
        parse_checkbox_file(source_path)


def test_parse_checkbox_file_rejects_missing_required_header(
    tmp_path: Path,
) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    headers = _make_checkbox_headers()
    headers[20] = None
    worksheet.append(headers)

    source_path = tmp_path / "missing-header-checkbox.xlsx"
    workbook.save(source_path)
    workbook.close()

    with pytest.raises(MissingCheckboxColumnError) as error_info:
        parse_checkbox_file(source_path)

    assert error_info.value.filename == "missing-header-checkbox.xlsx"
    assert error_info.value.missing_headers == ("Видано по оплатам",)
    assert str(error_info.value) == (
        "У Z-звіті Checkbox «missing-header-checkbox.xlsx» відсутня "
        "обов’язкова колонка: «Видано по оплатам». "
        "Книгу доходів не сформовано."
    )


def test_parse_checkbox_file_rejects_negative_amount(tmp_path: Path) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(_make_checkbox_headers())
    worksheet.append(
        list(
            _make_checkbox_row(
                _excel_datetime(2026, 6, 18, 8, 49),
                card_revenue=-1,
                card_refund=0,
                cash_revenue=0,
                cash_refund=0,
            )
        )
    )

    source_path = tmp_path / "negative-amount-checkbox.xlsx"
    workbook.save(source_path)
    workbook.close()

    with pytest.raises(InvalidCheckboxRowError, match="невід’ємним"):
        parse_checkbox_file(source_path)


@pytest.mark.parametrize("legacy_basis", ["gross", "net", "unusable"])
def test_payment_breakdown_is_authoritative_regardless_of_legacy_revenue_columns(
    tmp_path: Path, legacy_basis: str
) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(_make_checkbox_headers())
    for day, methods, received, refunded, card, card_refund, cash, cash_refund in [
        (1, "Готівка / Картка", "9008 / 33549", "360 / 0", 33549, 0, 9008, 360),
        (2, "Картка / Готівка", "30133 / 9992", "3151 / 444", 30133, 3151, 9992, 444),
        (
            3,
            "Choice / Готівка / Bolt / Переказ через QR-код / Картка",
            "300.10 / 500 / 70.40 / 800.15 / 1200.20",
            "25 / 40 / 12.35 / 60 / 75",
            Decimal("2370.85"),
            Decimal("172.35"),
            500,
            40,
        ),
    ]:
        row = list(
            _make_checkbox_row(
                _excel_datetime(2026, 10, day, 8, 0),
                card_revenue=card,
                card_refund=card_refund,
                cash_revenue=cash,
                cash_refund=cash_refund,
            )
        )
        row[18:21] = [methods, received, refunded]
        if legacy_basis == "net":
            row[25] = card - card_refund
            row[27] = cash - cash_refund
        elif legacy_basis == "unusable":
            row[25:29] = ["unused", None, "=1/0", None]
        sheet.append(row)
    source_path = tmp_path / "synthetic-checkbox-variants.xlsx"
    workbook.save(source_path)
    workbook.close()

    records = parse_checkbox_file(source_path)

    assert [(r.cash_net, r.card_net) for r in records] == [
        (Decimal(8648), Decimal(33549)),
        (Decimal(9548), Decimal(26982)),
        (Decimal(460), Decimal("2198.50")),
    ]
    assert records[0].cash_revenue == Decimal(9008)
    assert records[1].card_revenue == Decimal(30133)
    assert records[2].card_revenue == Decimal("2370.85")
    assert records[2].card_refund == Decimal("172.35")


@pytest.mark.parametrize(
    ("methods", "received", "refunded", "card_net", "cash_net"),
    [
        ("Картка", 100.25, Decimal("10.25"), "90", "0"),
        ("Готівка", "1\u00a0000,50", "200,25", "0", "800.25"),
        ("  КАРТКА / готівка ", "100 / 50", "10 / 5", "90", "45"),
        ("Готівка", 0, 10, "0", "-10"),
        ("Переказ через QR-код", "100.25", "10.25", "90", "0"),
        ("  BOLT ", "100.25", "10.25", "90", "0"),
        ("  CHOICE ", "1 000,50", "200,25", "800.25", "0"),
    ],
)
def test_parse_checkbox_row_supports_single_methods_and_normalized_values(
    methods: str,
    received: object,
    refunded: object,
    card_net: str,
    cash_net: str,
) -> None:
    row = list(
        _make_checkbox_row(
            _excel_datetime(2026, 6, 1, 8, 0),
            card_revenue=0,
            card_refund=0,
            cash_revenue=0,
            cash_refund=0,
        )
    )
    row[18:21] = [methods, received, refunded]

    record = parse_checkbox_row(tuple(row), COLUMN_INDEXES, Path("synthetic.xlsx"), 2)

    assert record.card_net == Decimal(card_net)
    assert record.cash_net == Decimal(cash_net)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("payment_methods", "Картка / Сертифікат", "невідомий"),
        ("payment_methods", "Картка / ", "порожній"),
        ("payment_methods", "Картка / КАРТКА", "повторюється"),
        ("payment_methods", "Choice / CHOICE", "повторюється"),
        ("payment_methods", "Bolt / BOLT", "повторюється"),
        ("payment_methods", "Картка", "очікується 1 сум"),
        ("received", "100", "очікується 2 сум"),
        ("received", "100 / 50 / 1", "отримано 3"),
        ("refunded", "0", "очікується 2 сум"),
        ("received", "100 / ", "required value is missing"),
        ("refunded", " / 0", "required value is missing"),
        ("received", "100 / NaN", "скінченним"),
        ("refunded", "Infinity / 0", "скінченним"),
        ("received", "-1 / 50", "невід’ємним"),
        ("received", "True / 50", "invalid value"),
        ("received", "100.001 / 50", "invalid monetary values"),
    ],
)
def test_invalid_payment_breakdown_never_falls_back_to_legacy_columns(
    field: str, value: object, message: str
) -> None:
    row = list(
        _make_checkbox_row(
            _excel_datetime(2026, 6, 1, 8, 0),
            card_revenue=100,
            card_refund=0,
            cash_revenue=50,
            cash_refund=0,
        )
    )
    row[COLUMN_INDEXES[field]] = value

    with pytest.raises(InvalidCheckboxRowError, match=message) as error_info:
        parse_checkbox_row(tuple(row), COLUMN_INDEXES, Path("synthetic.xlsx"), 7)

    assert "synthetic.xlsx" in str(error_info.value)
    assert "7" in str(error_info.value)


def test_excess_precision_cannot_be_hidden_by_cashless_total() -> None:
    row: list[object] = [None] * COLUMN_COUNT
    row[1] = _excel_datetime(2026, 6, 1, 8, 0)
    row[18:21] = ["Картка / Choice", "100.001 / 10.009", "0 / 0"]

    with pytest.raises(InvalidCheckboxRowError, match="invalid monetary values"):
        parse_checkbox_row(tuple(row), COLUMN_INDEXES, Path("synthetic.xlsx"), 2)


def test_duplicate_required_header_is_rejected(tmp_path: Path) -> None:
    workbook = Workbook()
    workbook.active.append(
        [
            "Дата відкриття",
            "Форми оплати (назви оплат)",
            "Одержано по оплатам",
            "Видано по оплатам",
            " ОДЕРЖАНО ПО ОПЛАТАМ ",
        ]
    )
    source_path = tmp_path / "duplicate-header.xlsx"
    workbook.save(source_path)
    workbook.close()

    with pytest.raises(InvalidCheckboxRowError, match="повторюється обов’язкова"):
        parse_checkbox_file(source_path)
