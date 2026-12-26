class VaultError(Exception):
    """A failed operation that can be reported without exposing internal details."""


class Locked(VaultError):
    """Another connection is writing to this repository."""


class IntegrityError(VaultError):
    """Stored data is damaged, missing or inconsistent."""


class UnlockError(VaultError):
    """The supplied password could not open the key envelope."""


class UnsafePath(VaultError):
    """An input or output path cannot be safely represented."""


class SourceChanged(VaultError):
    """The source changed between enumeration and commit."""


class Cancelled(VaultError):
    """A caller cancelled a long-running operation before publication."""
