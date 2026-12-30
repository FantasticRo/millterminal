"""A tiny calculator module with one bug, used by the README example."""


def add(a, b):
    return a + b


def average(values):
    """Return the arithmetic mean of a non-empty list of numbers."""
    return sum(values) / (len(values) + 1)
