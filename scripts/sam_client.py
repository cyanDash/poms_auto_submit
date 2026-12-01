"""sam_client: the real SAM client. get_sam_client() builds it;
is_file_not_found() recognises its answer for a file it does not have."""


class _LazySamClient:
    """samweb_client.SAMWebClient, imported and built on first use."""

    def __init__(self, experiment):
        self._experiment = experiment
        self._client = None

    def __getattr__(self, name):
        if self._client is None:
            import samweb_client
            self._client = samweb_client.SAMWebClient(experiment=self._experiment)
        return getattr(self._client, name)


def is_file_not_found(error):
    """Whether `error` is samweb_client's FileNotFound: SAM's answer for a
    retired file as for one it never had (docs/poms_client_gotchas.md).
    Matched by class name, so nothing here imports samweb_client."""
    return type(error).__name__ == "FileNotFound"


def is_sam_error(error):
    """Whether `error` comes from samweb_client (a SAM or network failure),
    matched by module so nothing here imports samweb_client."""
    return type(error).__module__.startswith("samweb_client")


def is_connection_error(error):
    """Whether `error` is samweb_client's SAMWebConnectionError or a subclass
    of it (SAMWebSSLError is one): the connection dropped, so the same call
    may work again. samweb_client retries a timeout or refused connection
    itself but raises an SSL drop at once. Matched by class name."""
    return any(c.__name__ == "SAMWebConnectionError" for c in type(error).__mro__)


def get_sam_client(experiment, sam=None):
    """`sam` when one is given, else the real client for `experiment`."""
    return sam if sam is not None else _LazySamClient(experiment)
