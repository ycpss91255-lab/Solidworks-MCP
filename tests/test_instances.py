import json
import tempfile
import unittest
from pathlib import Path

from solidworks_mcp.instances import list_instances, session_pid


def listing(pids=(100, 200), sessions=None, own=1, rot=(100, 200), session_file=None):
    sessions = sessions or {}
    return list_instances(
        session_file,
        pids=lambda: list(pids),
        session_of=lambda pid: sessions.get(pid, own),
        own_session=lambda: own,
        rot=lambda: set(rot),
        identity=lambda pid: f"2026-01-01T00:00:0{pid % 10}",
    )


class ListInstancesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def session_file(self, pid):
        path = self.root / "session.json"
        path.write_text(json.dumps({"pid": pid}), encoding="utf-8")
        return path

    def test_entries_are_sorted_with_identity_and_session(self):
        entries = listing(pids=(200, 100))
        self.assertEqual([e["pid"] for e in entries], [100, 200])
        self.assertEqual(entries[0]["started"], "2026-01-01T00:00:00")
        self.assertEqual(entries[0]["windows_session"], 1)

    def test_registered_process_in_own_session_is_pinnable(self):
        self.assertTrue(all(e["pinnable"] for e in listing()))

    def test_process_missing_from_rot_is_not_pinnable(self):
        by_pid = {e["pid"]: e for e in listing(rot=(100,))}
        self.assertTrue(by_pid[100]["pinnable"])
        self.assertFalse(by_pid[200]["pinnable"])

    def test_process_in_another_windows_session_is_not_pinnable(self):
        by_pid = {e["pid"]: e for e in listing(sessions={200: 0})}
        self.assertTrue(by_pid[100]["pinnable"])
        self.assertFalse(by_pid[200]["pinnable"])

    def test_this_chat_is_the_pid_in_the_session_file(self):
        by_pid = {e["pid"]: e for e in listing(session_file=self.session_file(200))}
        self.assertFalse(by_pid[100]["this_chat"])
        self.assertTrue(by_pid[200]["this_chat"])

    def test_no_session_file_marks_nothing_as_this_chat(self):
        self.assertFalse(any(e["this_chat"] for e in listing()))

    def test_unreadable_session_file_marks_nothing_as_this_chat(self):
        bad = self.root / "bad.json"
        bad.write_text("not json", encoding="utf-8")
        self.assertIsNone(session_pid(bad))
        self.assertIsNone(session_pid(self.root / "missing.json"))
        self.assertFalse(any(e["this_chat"] for e in listing(session_file=bad)))

    def test_identity_failure_does_not_hide_the_process(self):
        def broken(pid):
            raise RuntimeError("access denied")
        entries = list_instances(None, pids=lambda: [100], session_of=lambda p: 1,
                                 own_session=lambda: 1, rot=lambda: {100}, identity=broken)
        self.assertEqual(entries[0]["pid"], 100)
        self.assertIsNone(entries[0]["started"])

    def test_no_processes_gives_an_empty_list(self):
        self.assertEqual(listing(pids=()), [])


if __name__ == "__main__":
    unittest.main()
