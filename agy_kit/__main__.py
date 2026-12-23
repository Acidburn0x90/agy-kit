"""Main module entrypoint (`python3 -B -m agy_kit`)."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from agy_kit.plan_fast import try_fast_cli

if __name__ == "__main__":
    fast_rc = try_fast_cli(sys.argv[1:])
    if fast_rc is not None:
        raise SystemExit(fast_rc)
    from agy_kit.cli import main

    raise SystemExit(main())
