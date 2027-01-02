"""flowy lead: plan, confirm, run, status, rules (stub; task 2 of 873)."""
import sys


class GhError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def gh_json(args, ws):
    raise GhError(1, "not implemented")


def main(argv):
    print("not implemented", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
