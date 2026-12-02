"""Read SolidWorks API members that are properties on one connection and methods on another."""


def member(obj, name):
    """Value of a no-argument getter such as ``GetFirstDocument`` or ``GetSaveFlag``.

    On the late-bound ``CDispatch`` object that ``connect()`` returns these are
    properties, and calling the value raises a COM error (or ``'NoneType' object
    is not callable`` when it is ``None``). On a type-library wrapper
    (``gencache``) they are methods, and a plain bound method (a test double) is
    called. A COM object is callable too, so it is recognised by ``_oleobj_`` and
    kept as the value.
    """
    value = getattr(obj, name)
    if callable(value) and not hasattr(value, '_oleobj_'):
        value = value()
    return value
