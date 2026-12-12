"""Search the values displayed in the analysis step tables."""

import re
from datetime import date, datetime
from decimal import Decimal

from babel.numbers import get_currency_precision, get_currency_symbol
from django.conf import settings
from django.db.models import Case, DecimalField, Func, Q, TextField, Value, When
from django.db.models.functions import Abs, Mod
from django.db.models.lookups import Contains, Exact, StartsWith
from django.utils.dates import MONTHS_AP

from website.currency import get_currency_locale
from website.models import AccountCodeDescription


def _to_char(expression, pattern):
    return Func(expression, Value(pattern), function="TO_CHAR", output_field=TextField())


def transaction_date_q(text):
    """The table uses Django's English 'N j, Y' format. Also accept the date picker's input formats."""
    for fmt in settings.DATE_INPUT_FORMATS:
        try:
            return Q(date=datetime.strptime(text, fmt).date())
        except ValueError:
            pass

    # A four-digit fragment can only match the year. A comma in a date is followed
    # by a space, so a grouped amount like "1,234" needs no date formatting.
    if re.fullmatch(r"[0-9]{4}", text) and int(text):
        return Q(date__year=int(text))
    day_year = _to_char("date", "FMDD, YYYY")
    if re.fullmatch(r"[0-9]{1,3}|[0-9]{0,2},(?: [0-9]{1,4})?", text):
        return Q(Contains(day_year, text))

    # Match the month in Python so ordinary words never cause per-transaction date formatting.
    month, _, rest = text.casefold().partition(" ")
    months = []
    for number, label in MONTHS_AP.items():
        name = str(label).casefold()
        if month in name and (not rest or name.endswith(month)):
            months.append(number)
    if not months:
        return Q()
    if not rest:
        return Q(date__month__in=months)
    full = re.fullmatch(r"([0-9]{1,2}), ([0-9]{4})", rest)
    if full and len(months) == 1:
        try:
            return Q(date=date(int(full[2]), months[0], int(full[1])))
        except ValueError:
            return Q()
    return Q(date__month__in=months) & Q(StartsWith(day_year, rest))


def _rounded_amount_q(field, amount, unit):
    """Compare the stored decimal against the interval that Babel displays as this amount."""
    low, high = amount - unit / 2, amount + unit / 2
    # Half-even rounding includes both midpoints for an even last digit and neither for an odd one.
    if amount % (2 * unit) == 0:
        return Q(**{f"{field}__range": (low, high)})
    return Q(**{f"{field}__gt": low, f"{field}__lt": high})


def _amount_fragment(field, places, unit, grouped):
    # PostgreSQL rounds half away from zero. Truncate just the ties that Babel rounds down.
    magnitude = Abs(field)
    rounded = Case(
        When(
            Exact(Mod(magnitude, 2 * unit), unit / 2),
            then=Func(magnitude, Value(places), function="TRUNC", output_field=DecimalField()),
        ),
        default=magnitude,
    )
    # Both amount columns allow ten integer digits, plus one for a carry when rounding.
    pattern = "FM99,999,999,990" if grouped else "FM99999999990"
    if places:
        pattern += "." + "0" * places
    return _to_char(rounded, pattern)


def amount_q(field, text, analysis):
    """Match a visible amount in the table's en_US currency format, with optional grouping and symbol."""
    code = analysis.currency_code or settings.ISO_CURRENCY_CODE
    symbol = get_currency_symbol(code, locale=get_currency_locale(code)) if code else ""
    negative = text.startswith("-")
    digits = text.removeprefix("-")
    has_symbol = bool(symbol) and digits.casefold().startswith(symbol.casefold())
    if has_symbol:
        digits = digits[len(symbol) :].lstrip()
    if not re.fullmatch(r"[0-9,.]+", digits) or not any(c.isdigit() for c in digits):
        return Q()

    places = get_currency_precision(code)
    unit = Decimal(1).scaleb(-places)
    # A sign or currency symbol anchors the start of the amount. Without either,
    # "234.56" must also find "$1,234.56", so a numeric equality test would miss rows.
    anchored = has_symbol or negative
    fraction = rf"\.[0-9]{{{places}}}" if places else ""
    if anchored and re.fullmatch(r"(?:[0-9]{1,11}|[0-9]{1,3}(?:,[0-9]{3}){1,3})" + fraction, digits):
        amount = Decimal(digits.replace(",", ""))
        match = _rounded_amount_q(field, -amount if negative else amount, unit)
    else:
        display = _amount_fragment(field, places, unit, grouped="," in digits)
        match = Q(StartsWith(display, digits) if anchored else Contains(display, digits))
    if anchored:
        sign = "lt" if negative else "gte"
        match &= Q(**{f"{field}__{sign}": 0})
    sensitive = AccountCodeDescription.objects.filter(sensitive_data=True).values("account_code")
    return ~Q(account_code__in=sensitive) & match
