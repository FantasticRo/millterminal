import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from calc import add, average  # noqa: E402


def test_add():
    assert add(2, 3) == 5


def test_average_of_three():
    assert average([2, 4, 6]) == 4


def test_average_of_one():
    assert average([5]) == 5
