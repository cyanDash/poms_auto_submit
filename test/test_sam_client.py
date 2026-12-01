from sam_client import get_sam_client, is_file_not_found


def test_real_client_is_built_on_first_use_only(monkeypatch):
    import sys
    import types

    built = []

    class SAMWebClient:
        def __init__(self, experiment):
            built.append(experiment)

        def listFiles(self, defname=None):
            return [defname]

    monkeypatch.setitem(sys.modules, "samweb_client", types.SimpleNamespace(SAMWebClient=SAMWebClient))

    sam = get_sam_client("sbnd")
    assert built == []
    assert sam.listFiles(defname="ds") == ["ds"]
    assert sam.listFiles(defname="ds2") == ["ds2"]
    assert built == ["sbnd"]


def test_file_not_found_is_recognised_by_class_name_only():
    from helpers import FileNotFound

    assert is_file_not_found(FileNotFound("File 'f' not found")) is True
    assert is_file_not_found(RuntimeError("File 'f' not found")) is False


def test_given_client_is_returned_as_it_is():
    given = object()

    assert get_sam_client("sbnd", given) is given


def test_is_sam_error_matches_samweb_client_exceptions_by_module():
    import sam_client

    SamError = type("Error", (Exception,), {"__module__": "samweb_client.exceptions"})

    assert sam_client.is_sam_error(SamError("down")) is True
    assert sam_client.is_sam_error(ValueError("x")) is False


def test_a_connection_error_is_recognised_by_class_name_through_its_parents():
    import sam_client

    Connection = type("SAMWebConnectionError", (Exception,), {})
    Ssl = type("SAMWebSSLError", (Connection,), {})

    assert sam_client.is_connection_error(Ssl("EOF")) is True
    assert sam_client.is_connection_error(Connection("down")) is True
    assert sam_client.is_connection_error(OSError("disk")) is False
    assert sam_client.is_connection_error(type("HTTPError", (Exception,), {})("403")) is False
