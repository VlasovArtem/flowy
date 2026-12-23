#!/usr/bin/env python3
"""Stop hook: block a stop while the bound feature has an open polled need and no waiter runs."""
import sys


def main():
    # not implemented: allow the stop
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"flowy-stop-guard: {e}", file=sys.stderr)
        sys.exit(0)
