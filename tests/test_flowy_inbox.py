"""bin/flowy_inbox.py: write, list, read, delete and set aside inputs."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_inbox  # noqa: E402
import flowy_store  # noqa: E402


def event(input_id="req-1", **extra):
    e = {"v": "coord-1", "id": input_id, "type": "request", "feature": "f", "ts": "2026-12-27T14:00:00",
         "data": {"kind": "retry", "payload": {}}}
    e.update(extra)
    return e


class FailReplace(flowy_store.FileOps):
    def replace(self, src, dst):
        raise OSError("rename failed")


class FailFsync(flowy_store.FileOps):
    def fsync_file(self, fd):
        raise OSError("fsync failed")


class InboxTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.inbox = self.root / "inbox"

    def names(self):
        return [p.name for p in flowy_inbox.list_inputs(self.inbox)]

    def rejected(self):
        folder = self.inbox / "rejected"
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def plant(self, name, content=b"{}"):
        self.inbox.mkdir(exist_ok=True)
        (self.inbox / name).write_bytes(content if isinstance(content, bytes) else content.encode())
        return self.inbox / name

    def test_write_creates_named_file_and_reads_back(self):
        path = flowy_inbox.write(self.inbox, event("a-1"), ts_ns=123)
        self.assertEqual(path.name, "00000000000000000123-a-1.json")
        self.assertEqual(flowy_inbox.id_of(path.name), "a-1")
        self.assertEqual(flowy_inbox.read(path), event("a-1"))
        self.assertEqual(sorted(p.name for p in self.inbox.iterdir()), [path.name])

    def test_id_of_rejects_other_names(self):
        for name in ("a.json", "123-a.json", "00000000000000000123-a.json.tmp", "00000000000000000123-.json",
                     "00000000000000000123-a/b.json"):
            self.assertIsNone(flowy_inbox.id_of(name), name)

    def test_arrival_order_beats_id_order(self):
        # ids start with hashes and types: name order of the ids is not arrival order
        for i, input_id in enumerate(("t9-a1-ffff", "req-0000", "pr-3-1-abc-open-pending", "sc-00", "t1-a1-0000")):
            flowy_inbox.write(self.inbox, event(input_id), ts_ns=1000 + i)
        self.assertEqual([flowy_inbox.id_of(n) for n in self.names()],
                         ["t9-a1-ffff", "req-0000", "pr-3-1-abc-open-pending", "sc-00", "t1-a1-0000"])

    def test_zero_padding_keeps_order_across_digit_counts(self):
        flowy_inbox.write(self.inbox, event("b"), ts_ns=10)
        flowy_inbox.write(self.inbox, event("a"), ts_ns=9)
        self.assertEqual([flowy_inbox.id_of(n) for n in self.names()], ["a", "b"])

    def test_same_timestamp_ties_by_name(self):
        flowy_inbox.write(self.inbox, event("b"), ts_ns=5)
        flowy_inbox.write(self.inbox, event("a"), ts_ns=5)
        self.assertEqual([flowy_inbox.id_of(n) for n in self.names()], ["a", "b"])

    def test_later_timestamp_lists_later(self):
        flowy_inbox.write(self.inbox, event("z"), ts_ns=10)
        flowy_inbox.write(self.inbox, event("a"), ts_ns=20)
        self.assertEqual([flowy_inbox.id_of(n) for n in self.names()], ["z", "a"])

    def test_same_id_same_payload_is_noop(self):
        first = flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        again = flowy_inbox.write(self.inbox, event("x"), ts_ns=2)
        self.assertEqual(first, again)
        self.assertEqual(len(self.names()), 1)

    def test_same_id_other_payload_is_rejected(self):
        flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        with self.assertRaises(flowy_inbox.InboxError):
            flowy_inbox.write(self.inbox, event("x", ts="2027-01-01T00:00:00"), ts_ns=2)
        self.assertEqual(len(self.names()), 1)

    def test_write_refuses_invalid_event(self):
        for bad in (event("bad id"), event(type="nope"), event(v="coord-2"), event(attempt=-1),
                    event(data=[]), event(task=1)):
            with self.assertRaises(flowy_inbox.InboxError):
                flowy_inbox.write(self.inbox, bad)
        self.assertEqual(self.names(), [])

    def test_write_refuses_secret_and_oversized(self):
        with self.assertRaises(flowy_inbox.InboxError):
            flowy_inbox.write(self.inbox, event(data={"t": "ghp_" + "a" * 30}))
        with self.assertRaises(flowy_inbox.InboxError):
            flowy_inbox.write(self.inbox, event(data={f"k{i}": "x" * 1500 for i in range(12)}))
        self.assertEqual(self.names(), [])

    def test_write_that_stops_before_rename_leaves_no_input(self):
        with self.assertRaises(OSError):
            flowy_inbox.write(self.inbox, event("x"), ts_ns=1, ops=FailReplace())
        self.assertEqual(self.names(), [])
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_failed_fsync_leaves_no_input(self):
        with self.assertRaises(OSError):
            flowy_inbox.write(self.inbox, event("x"), ts_ns=1, ops=FailFsync())
        self.assertEqual(list(self.inbox.iterdir()), [])

    def test_leftover_tmp_is_never_listed_or_taken(self):
        self.plant("00000000000000000001-half.json.tmp", '{"v": "coord-1", "id": "ha')
        self.assertEqual(self.names(), [])
        self.assertIsNone(flowy_inbox.take(self.inbox))
        self.assertEqual(self.rejected(), [])
        flowy_inbox.write(self.inbox, event("ok"), ts_ns=2)
        self.assertEqual([flowy_inbox.id_of(n) for n in self.names()], ["ok"])

    def test_list_ignores_rejected_folder_and_missing_inbox(self):
        self.assertEqual(self.names(), [])
        (self.inbox / "rejected").mkdir(parents=True)
        self.assertEqual(self.names(), [])

    def test_stray_name_is_set_aside_with_reason(self):
        self.plant("notes.txt", "hi")
        flowy_inbox.write(self.inbox, event("ok"), ts_ns=1)
        self.assertEqual([flowy_inbox.id_of(n) for n in self.names()], ["ok"])
        self.assertEqual(self.rejected(), ["notes.txt", "notes.txt.reason"])
        self.assertIn("file name", (self.inbox / "rejected" / "notes.txt.reason").read_text())

    def test_bad_json_is_set_aside_and_does_not_block(self):
        self.plant("00000000000000000001-bad.json", "{not json")
        flowy_inbox.write(self.inbox, event("good"), ts_ns=2)
        path, got = flowy_inbox.take(self.inbox)
        self.assertEqual(got["id"], "good")
        self.assertEqual(self.rejected(), ["00000000000000000001-bad.json", "00000000000000000001-bad.json.reason"])
        self.assertIn("JSON", (self.inbox / "rejected" / "00000000000000000001-bad.json.reason").read_text())

    def test_invalid_envelope_is_set_aside(self):
        self.plant("00000000000000000001-x.json", json.dumps(event("x", type="nope")))
        self.assertIsNone(flowy_inbox.take(self.inbox))
        self.assertEqual(len(self.rejected()), 2)

    def test_id_differing_from_file_name_is_set_aside(self):
        self.plant("00000000000000000001-other.json", json.dumps(event("x")))
        self.assertIsNone(flowy_inbox.take(self.inbox))
        self.assertIn("file name", (self.inbox / "rejected" / "00000000000000000001-other.json.reason").read_text())

    def test_oversized_file_is_set_aside(self):
        big = json.dumps(event("big", data={"pad": "x" * 20000}))
        self.plant("00000000000000000001-big.json", big)
        flowy_inbox.write(self.inbox, event("ok"), ts_ns=2)
        self.assertEqual(flowy_inbox.take(self.inbox)[1]["id"], "ok")
        self.assertIn("16384", (self.inbox / "rejected" / "00000000000000000001-big.json.reason").read_text())

    def test_symlink_is_set_aside_and_target_untouched(self):
        target = self.root / "outside.json"
        target.write_text(json.dumps(event("link")))
        self.inbox.mkdir()
        os.symlink(target, self.inbox / "00000000000000000001-link.json")
        self.assertIsNone(flowy_inbox.take(self.inbox))
        self.assertTrue(target.exists())
        self.assertEqual(len(self.rejected()), 2)

    def test_unreadable_file_is_set_aside(self):
        path = self.plant("00000000000000000001-lock.json", json.dumps(event("lock")))
        os.chmod(path, 0)
        self.addCleanup(lambda: os.chmod(path, 0o644) if path.exists() else None)
        if os.access(path, os.R_OK):
            self.skipTest("running as a user that ignores file modes")
        flowy_inbox.write(self.inbox, event("ok"), ts_ns=2)
        self.assertEqual(flowy_inbox.take(self.inbox)[1]["id"], "ok")
        self.assertEqual(len(self.rejected()), 2)

    def test_directory_named_like_input_is_set_aside(self):
        self.inbox.mkdir()
        (self.inbox / "00000000000000000001-dir.json").mkdir()
        self.assertIsNone(flowy_inbox.take(self.inbox))
        self.assertEqual(len(self.rejected()), 2)

    def test_set_aside_twice_with_same_name_keeps_both(self):
        for _ in range(2):
            self.plant("00000000000000000001-bad.json", "x")
            flowy_inbox.take(self.inbox)
        self.assertEqual(len([n for n in self.rejected() if not n.endswith(".reason")]), 2)

    def test_delete_removes_and_missing_is_fine(self):
        path = flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        flowy_inbox.delete(path)
        flowy_inbox.delete(path)
        self.assertEqual(self.names(), [])

    def test_crash_between_save_and_delete_reads_input_again(self):
        flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        flowy_store.save(self.root, {"seen": ["x"]})  # saved, then the process dies before delete
        path, got = flowy_inbox.take(self.inbox)
        self.assertEqual(got["id"], "x")
        self.assertEqual(flowy_store.load(self.root), {"seen": ["x"]})
        flowy_inbox.delete(path)
        self.assertIsNone(flowy_inbox.take(self.inbox))

    def test_consume_saves_before_it_deletes(self):
        flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        log = []

        def save(state):
            log.append(("save", state, self.names()))

        got = flowy_inbox.consume(self.inbox, lambda e: {"handled": e["id"]}, save)
        self.assertEqual(got["id"], "x")
        self.assertEqual(log, [("save", {"handled": "x"}, ["00000000000000000001-x.json"])])
        self.assertEqual(self.names(), [])

    def test_consume_keeps_input_when_save_fails(self):
        flowy_inbox.write(self.inbox, event("x"), ts_ns=1)

        def save(state):
            raise OSError("disk full")

        with self.assertRaises(OSError):
            flowy_inbox.consume(self.inbox, lambda e: {}, save)
        self.assertEqual(len(self.names()), 1)

    def test_consume_keeps_input_when_handle_fails(self):
        flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        saved = []

        def handle(e):
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            flowy_inbox.consume(self.inbox, handle, saved.append)
        self.assertEqual(saved, [])
        self.assertEqual(len(self.names()), 1)

    def test_consume_empty_inbox_returns_none(self):
        self.assertIsNone(flowy_inbox.consume(self.inbox, lambda e: {}, lambda s: None))

    def test_consume_takes_oldest_first(self):
        flowy_inbox.write(self.inbox, event("t9-a"), ts_ns=1)
        flowy_inbox.write(self.inbox, event("a-first"), ts_ns=2)
        seen = []
        while flowy_inbox.consume(self.inbox, lambda e: seen.append(e["id"]) or {}, lambda s: None):
            pass
        self.assertEqual(seen, ["t9-a", "a-first"])

    def test_two_files_with_one_id_are_both_listed(self):
        # the same-id check is best effort: the consumer dedupes by id (seen)
        self.plant(flowy_inbox.name_for(1, "x"), json.dumps(event("x")))
        self.plant(flowy_inbox.name_for(2, "x"), json.dumps(event("x", ts="2027-01-01T00:00:00")))
        self.assertEqual([flowy_inbox.id_of(n) for n in self.names()], ["x", "x"])
        seen, handled = set(), []
        while True:
            got = flowy_inbox.take(self.inbox)
            if got is None:
                break
            if got[1]["id"] not in seen:
                seen.add(got[1]["id"])
                handled.append(got[1])
            flowy_inbox.delete(got[0])
        self.assertEqual(len(handled), 1)

    def test_write_skips_same_id_file_that_vanished(self):
        path = flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        real = flowy_inbox.read

        def vanish(p, *a):
            os.unlink(p)
            return real(p, *a)

        with mock.patch.object(flowy_inbox, "read", vanish):
            new = flowy_inbox.write(self.inbox, event("x", ts="2027-01-01T00:00:00"), ts_ns=2)
        self.assertNotEqual(new, path)
        self.assertEqual(self.names(), [new.name])

    def test_write_skips_corrupt_same_id_file(self):
        self.plant(flowy_inbox.name_for(1, "x"), "{broken")
        new = flowy_inbox.write(self.inbox, event("x"), ts_ns=2)
        self.assertEqual(flowy_inbox.read(new), event("x"))

    def test_write_validates_ts_ns_and_nan(self):
        for bad in (-1, 10 ** 20, 1.5, "1", True):
            with self.assertRaises(flowy_inbox.InboxError):
                flowy_inbox.write(self.inbox, event("x"), ts_ns=bad)
        with self.assertRaises(flowy_inbox.InboxError):
            flowy_inbox.write(self.inbox, event("x", data={"n": float("nan")}), ts_ns=1)
        with self.assertRaises(flowy_inbox.InboxError):
            flowy_inbox.write(self.inbox, event("x", data={"n": float("inf")}), ts_ns=1)
        self.assertEqual(self.names(), [])

    def test_read_error_while_reading_is_inbox_error(self):
        path = flowy_inbox.write(self.inbox, event("x"), ts_ns=1)
        with mock.patch("os.fdopen", side_effect=OSError(5, "Input/output error")):
            with self.assertRaises(flowy_inbox.InboxError):
                flowy_inbox.read(path)

    def test_set_aside_never_raises_when_rejected_is_a_file(self):
        bad = self.plant("00000000000000000001-bad.json", "{x")
        (self.inbox / "rejected").write_text("in the way")
        self.assertIsNone(flowy_inbox.take(self.inbox))
        self.assertFalse(bad.exists())

    def test_set_aside_never_raises_when_rename_fails(self):
        bad = self.plant("00000000000000000001-bad.json", "{x")
        with mock.patch("os.rename", side_effect=OSError(18, "cross-device")):
            self.assertIsNone(flowy_inbox.set_aside(self.inbox, bad, "why"))
        self.assertFalse(bad.exists())
        self.assertEqual(self.names(), [])


if __name__ == "__main__":
    unittest.main()
