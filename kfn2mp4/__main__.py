# SPDX-License-Identifier: GPL-3.0-or-later
"""``python -m kfn2mp4`` — same as the ``kfn2mp4`` console script."""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
