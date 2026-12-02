import json
import tempfile
import unittest
from pathlib import Path

from solidworks_mcp.instances import StopRefused, stop_instance, unsaved_titles

STARTED = "2026-01-01T00:00:00"


class FakeDoc:
    def __init__(self, title, dirty, nxt=None):
        self.title, self.dirty, self.nxt = title, dirty, nxt

    @property
    def GetTitle(self):
        return self.title

    def GetSaveFlag(self):
        return self.dirty

    def GetNext(self):
        return self.nxt


def docs(*specs):
    head = None
    for title, dirty in reversed(specs):
        head = FakeDoc(title, dirty, head)
    return head


class FakeApp:
    """SolidWorks stand-in: ExitApp makes the process disappear after `exit_after` polls."""

    def __init__(self, world, first=None, exit_after=0, exit_raises=False):
        self.world, self.first = world, first
        self.exit_after, self.exit_raises = exit_after, exit_raises
        self.exit_calls = 0

    def GetFirstDocument(self):
        return self.first

    def ExitApp(self):
        self.exit_calls += 1
        self.world.exit_in = self.exit_after
        if self.exit_raises:
            raise RuntimeError("RPC server unavailable")


class World:
    """Process table, clock and sleep in one place."""

    def __init__(self):
        self.alive = True
        self.exit_in = None
        self.now = 0.0
        self.terminated = []

    def identity(self, pid):
        if self.exit_in is not None and self.exit_in <= 0:
            self.alive = False
        return STARTED if self.alive else None

    def sleep(self, seconds):
        self.now += seconds
        if self.exit_in is not None:
            self.exit_in -= 1

    def clock(self):
        return self.now

    def terminate(self, pid):
        self.terminated.append(pid)
        self.alive = False


class StopInstanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.session = Path(self.temp.name) / "session.json"
        self.session.write_text(json.dumps({"pid": 100}), encoding="utf-8")
        self.world = World()

    def stop(self, app=None, pid=100, force=False, timeout=5.0, session=True, connect_error=None):
        def connect(p):
            if connect_error:
                raise connect_error
            return app
        return stop_instance(pid, self.session if session else None, force, timeout, 1.0,
                             connect=connect, identity=self.world.identity,
                             terminate=self.world.terminate, sleep=self.world.sleep,
                             clock=self.world.clock)

    def test_clean_instance_exits_through_exitapp(self):
        app = FakeApp(self.world, docs(("Part1", False)), exit_after=2)
        result = self.stop(app)
        self.assertEqual((result["method"], result["discarded"]), ("exit", []))
        self.assertEqual(app.exit_calls, 1)
        self.assertEqual(self.world.terminated, [])

    def test_instance_with_no_documents_exits(self):
        self.assertEqual(self.stop(FakeApp(self.world, None))["method"], "exit")

    def test_unsaved_document_is_refused_and_exitapp_never_called(self):
        app = FakeApp(self.world, docs(("Part1", False), ("Part2", True)))
        with self.assertRaises(StopRefused) as caught:
            self.stop(app)
        self.assertIn("Part2", str(caught.exception))
        self.assertNotIn("Part1", str(caught.exception))
        self.assertEqual(app.exit_calls, 0)
        self.assertTrue(self.world.alive)

    def test_force_discards_unsaved_documents_and_reports_them(self):
        app = FakeApp(self.world, docs(("Part2", True)), exit_after=1)
        result = self.stop(app, force=True)
        self.assertEqual((result["method"], result["discarded"]), ("exit", ["Part2"]))
        self.assertEqual(app.exit_calls, 1)

    def test_another_chats_pid_is_refused_without_connecting(self):
        with self.assertRaises(StopRefused) as caught:
            self.stop(FakeApp(self.world), pid=200, force=True)
        self.assertIn("another chat", str(caught.exception))
        self.assertTrue(self.world.alive)

    def test_missing_or_unreadable_session_file_is_refused(self):
        with self.assertRaises(StopRefused):
            self.stop(FakeApp(self.world), session=False)
        self.session.write_text("not json", encoding="utf-8")
        with self.assertRaises(StopRefused):
            self.stop(FakeApp(self.world))

    def test_already_exited_instance_is_reported_not_connected(self):
        self.world.alive = False
        result = self.stop(connect_error=AssertionError("must not connect"))
        self.assertEqual(result["method"], "already_exited")

    def test_instance_that_will_not_exit_is_left_running_without_force(self):
        app = FakeApp(self.world, None, exit_after=999)
        with self.assertRaises(StopRefused) as caught:
            self.stop(app, timeout=3.0)
        self.assertIn("did not exit", str(caught.exception))
        self.assertEqual(self.world.terminated, [])
        self.assertTrue(self.world.alive)

    def test_force_terminates_an_instance_that_will_not_exit(self):
        app = FakeApp(self.world, None, exit_after=999)
        result = self.stop(app, force=True, timeout=3.0)
        self.assertEqual(result["method"], "terminated")
        self.assertEqual(self.world.terminated, [100])

    def test_uninspectable_instance_is_refused_without_force(self):
        with self.assertRaises(StopRefused) as caught:
            self.stop(connect_error=RuntimeError("native fault marker"))
        self.assertIn("could not be inspected", str(caught.exception))
        self.assertEqual(self.world.terminated, [])

    def test_force_terminates_an_uninspectable_instance(self):
        result = self.stop(connect_error=RuntimeError("native fault marker"), force=True)
        self.assertEqual((result["method"], self.world.terminated), ("terminated", [100]))

    def test_exitapp_error_while_process_goes_away_is_still_a_clean_exit(self):
        app = FakeApp(self.world, None, exit_after=1, exit_raises=True)
        result = self.stop(app)
        self.assertEqual(result["method"], "exit")
        self.assertIn("RPC server unavailable", result["exit_call_error"])

    def test_pid_reused_by_another_application_is_never_terminated(self):
        app = FakeApp(self.world, None, exit_after=999)

        def identity(pid):
            # Valid until ExitApp, then the PID belongs to another program.
            if app.exit_calls == 0:
                return STARTED
            raise RuntimeError(f"PID {pid} now belongs to another application")
        result = stop_instance(100, self.session, True, 2.0, 1.0, connect=lambda p: app,
                               identity=identity, terminate=self.world.terminate,
                               sleep=self.world.sleep, clock=self.world.clock)
        self.assertEqual(result["method"], "exit")
        self.assertEqual(self.world.terminated, [])


class ComDoc:
    """Like a late-bound COM document: getters are properties, calling the object fails."""
    _oleobj_ = object()

    def __init__(self, title, dirty, nxt=None):
        self._title, self._dirty, self._next = title, dirty, nxt

    GetTitle = property(lambda self: self._title)
    GetSaveFlag = property(lambda self: self._dirty)
    GetNext = property(lambda self: self._next)

    def __call__(self, *args):
        raise RuntimeError("member not found")


class ComApp:
    _oleobj_ = object()

    def __init__(self, world, specs):
        self.world, self.exit_calls = world, 0
        head = None
        for title, dirty in reversed(specs):
            head = ComDoc(title, dirty, head)
        self._first = head

    GetFirstDocument = property(lambda self: self._first)

    def ExitApp(self):
        self.exit_calls += 1
        self.world.exit_in = 0


class ComConnectionTests(unittest.TestCase):
    """Regression: on a real connection GetFirstDocument/GetSaveFlag/GetNext are properties."""

    def test_unsaved_titles_reads_properties_not_calls(self):
        app = ComApp(World(), [("A", False), ("B", True), ("C", True)])
        self.assertEqual(unsaved_titles(app), ["B", "C"])

    def test_no_open_documents_is_not_an_error(self):
        self.assertEqual(unsaved_titles(ComApp(World(), [])), [])

    def test_stop_refuses_a_dirty_document_on_a_property_style_connection(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        session = Path(temp.name) / "session.json"
        session.write_text(json.dumps({"pid": 100}), encoding="utf-8")
        world = World()
        app = ComApp(world, [("Part1", True)])
        with self.assertRaises(StopRefused) as caught:
            stop_instance(100, session, False, 5.0, 1.0, connect=lambda p: app,
                          identity=world.identity, terminate=world.terminate,
                          sleep=world.sleep, clock=world.clock)
        self.assertIn("unsaved changes in: Part1", str(caught.exception))
        self.assertEqual(app.exit_calls, 0)


class UnsavedTitlesTests(unittest.TestCase):
    def test_only_dirty_documents_are_named(self):
        app = FakeApp(World(), docs(("A", False), ("B", True), ("C", True)))
        self.assertEqual(unsaved_titles(app), ["B", "C"])

    def test_unreadable_document_counts_as_unsaved(self):
        class Broken(FakeDoc):
            def GetSaveFlag(self):
                raise RuntimeError("busy")
        app = FakeApp(World(), Broken("X", False))
        self.assertEqual(unsaved_titles(app), ["<unreadable document>"])


if __name__ == "__main__":
    unittest.main()
