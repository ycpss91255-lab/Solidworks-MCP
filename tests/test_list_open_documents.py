import unittest

from solidworks_mcp.automation.documents import DocumentOperations
from solidworks_mcp.utils.com_access import member


class Lister(DocumentOperations):
    is_connected = True

    def __init__(self, app):
        self._sw_app = app

    def _result(self, success, message, error_code=0, data=None):
        return {"success": success, "message": message, "data": data}


class PropertyDoc:
    """Late-bound COM document: getters are properties and calling the object fails."""
    _oleobj_ = object()

    def __init__(self, title, doc_type, nxt=None):
        self._title, self._type, self._next = title, doc_type, nxt

    GetTitle = property(lambda self: self._title)
    GetType = property(lambda self: self._type)
    GetNext = property(lambda self: self._next)

    def __call__(self, *args):
        raise RuntimeError("member not found")


class PropertyApp:
    _oleobj_ = object()

    def __init__(self, specs):
        head = None
        for title, doc_type in reversed(specs):
            head = PropertyDoc(title, doc_type, head)
        self._first = head

    GetFirstDocument = property(lambda self: self._first)


class MethodDoc:
    """Type-library wrapper: the same getters are methods."""

    def __init__(self, title, doc_type, nxt=None):
        self._title, self._type, self._next = title, doc_type, nxt

    def GetTitle(self):
        return self._title

    def GetType(self):
        return self._type

    def GetNext(self):
        return self._next


class MethodApp:
    def __init__(self, specs):
        head = None
        for title, doc_type in reversed(specs):
            head = MethodDoc(title, doc_type, head)
        self._first = head

    def GetFirstDocument(self):
        return self._first


SPECS = [("Part1", 1), ("Asm1", 2), ("Drw1", 3)]
EXPECTED = [{"title": "Part1", "type": "Part"},
            {"title": "Asm1", "type": "Assembly"},
            {"title": "Drw1", "type": "Drawing"}]


class ListOpenDocumentsTests(unittest.TestCase):
    def test_property_style_connection_lists_every_document(self):
        result = Lister(PropertyApp(SPECS)).list_open_documents()
        self.assertTrue(result["success"], result["message"])
        self.assertEqual(result["data"]["documents"], EXPECTED)

    def test_property_style_connection_with_nothing_open_gives_an_empty_list(self):
        result = Lister(PropertyApp([])).list_open_documents()
        self.assertTrue(result["success"], result["message"])
        self.assertEqual(result["data"]["documents"], [])
        self.assertEqual(result["message"], "0 document(s) open")

    def test_method_style_connection_still_works(self):
        result = Lister(MethodApp(SPECS)).list_open_documents()
        self.assertTrue(result["success"], result["message"])
        self.assertEqual(result["data"]["documents"], EXPECTED)

    def test_unknown_document_type_is_labelled(self):
        result = Lister(PropertyApp([("Odd", 99)])).list_open_documents()
        self.assertEqual(result["data"]["documents"], [{"title": "Odd", "type": "Unknown"}])

    def test_unreadable_document_is_skipped_without_hiding_the_rest(self):
        class Broken(PropertyDoc):
            GetTitle = property(lambda self: (_ for _ in ()).throw(RuntimeError("busy")))
        app = PropertyApp([("Good", 1)])
        app._first = Broken("x", 1, app._first)
        result = Lister(app).list_open_documents()
        self.assertEqual(result["data"]["documents"], [{"title": "Good", "type": "Part"}])


class MemberTests(unittest.TestCase):
    def test_calling_a_property_style_com_object_would_fail(self):
        app = PropertyApp(SPECS)
        with self.assertRaises(RuntimeError):
            app.GetFirstDocument()  # the old call style, the reported bug
        self.assertEqual(member(app, "GetFirstDocument").GetTitle, "Part1")

    def test_none_property_is_returned_not_called(self):
        self.assertIsNone(member(PropertyApp([]), "GetFirstDocument"))

    def test_plain_values_are_returned_as_they_are(self):
        self.assertEqual(member(PropertyDoc("T", 1), "GetTitle"), "T")


if __name__ == "__main__":
    unittest.main()
