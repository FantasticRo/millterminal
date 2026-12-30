"""``python -m llt``: the same command as ``millterminal``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
