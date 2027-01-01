"""Hide the workspaces of this checkout from `flowy_config`, as in CI, which has none.

In a test process, listing the checkout's `workspaces/` gives nothing, whether it is the default registry or
passed as `root`. Scripts started as processes are not changed, and neither is a copy of the engine that a
test makes in a temp folder."""
import importlib.abc
import importlib.machinery
import pathlib
import sys

BIN = pathlib.Path(__file__).resolve().parent.parent / "bin"
HIDDEN = BIN.parent / "workspaces"


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name != "flowy_config":
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or pathlib.Path(spec.origin).resolve().parent != BIN:
            return spec
        load = spec.loader.exec_module

        def exec_module(module):
            load(module)
            scan = module._scan

            def _scan(root=None):
                root = pathlib.Path(root) if root is not None else module.WSROOT
                return ({}, {}, []) if root == HIDDEN else scan(root)

            module._scan = _scan

        spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, _Finder())
