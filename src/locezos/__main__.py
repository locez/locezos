"""Allow running via `python3 -m locezos`."""

import sys

if len(sys.argv) >= 2 and sys.argv[1] == "__complete":
    from .complete_engine import run_complete_cli

    run_complete_cli(sys.argv[2:])
    raise SystemExit(0)

from .cli import main

if __name__ == "__main__":
    main()
