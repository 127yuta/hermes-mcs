"""Share office report dates, rounding and unread values between statistics providers."""
from datetime import datetime
from statistics import mean, median

from site_time import JST

# An unread figure is exported as null with its label in "unavailable".
# A figure with no denominator is also null, but the source was read.
UNREAD = object()


def day_at(ts):
    return datetime.fromtimestamp(ts, JST).date()


def ratio(n, total):
    return round(n * 100 / total, 1) if total else None


def average(values):
    return round(mean(values), 2) if values else None


def middle(values):
    return round(median(values), 2) if values else None
