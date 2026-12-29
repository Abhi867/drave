"""Allow ``python -m drave``.

The scheduler invokes Drave this way rather than through the console script,
because ``-m`` works from a virtualenv that is not on PATH.
"""

from __future__ import annotations

import sys

from drave.cli import main

if __name__ == "__main__":
    sys.exit(main())
