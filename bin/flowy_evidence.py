"""Check results recorded per tree, and what the gate is still missing."""
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import flowy_scope  # noqa: E402,F401


def tree_id(repo_dir, paths) -> str:
    raise NotImplementedError("tree_id: not implemented")


def evaluate(task_dir, repo_dir, tree, base, commands) -> list:
    raise NotImplementedError("evaluate: not implemented")


if __name__ == "__main__":
    print("flowy_evidence: not implemented", file=sys.stderr)
    sys.exit(1)
