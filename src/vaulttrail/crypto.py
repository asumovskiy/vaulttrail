"""Key envelope and authenticated records for the v1 on-disk format."""

import hashlib
import hmac
import os
from dataclasses import dataclass, field

import zstandard as zstd
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .errors import IntegrityError, UnlockError, VaultError

FORMAT = b"vaulttrail/v1/"
MAX_CHUNK = 1024 * 1024
MAX_MANIFEST = 64 * 1024 * 1024
MAX_CATALOG = 8 * 1024 * 1024
NONCE = 12
TAG = 16
ENVELOPE = 16 + NONCE + 32 + TAG


def check_password(password: str) -> None:
    if (
        not 12 <= len(password) <= 1024
        or password.isspace()
        or any(c in "\r\n\x00" or 0xD800 <= ord(c) <= 0xDFFF for c in password)
    ):
        raise VaultError("Use a single-line passphrase between 12 and 1024 characters")


def _wrapping_key(password: str, salt: bytes) -> AESGCM:
    # RFC 9106 second recommended profile. Costs are fixed by the format, never read from disk.
    kdf = Argon2id(salt=salt, length=32, iterations=3, lanes=4, memory_cost=65536)
    return AESGCM(kdf.derive(password.encode("utf-8")))


def _seal(key: AESGCM, data: bytes, context: bytes) -> bytes:
    nonce = os.urandom(NONCE)
    return nonce + key.encrypt(nonce, data, context)


def _open(key: AESGCM, data: bytes, context: bytes) -> bytes:
    if len(data) < NONCE + TAG:
        raise IntegrityError("Truncated encrypted record")
    try:
        return key.decrypt(data[:NONCE], data[NONCE:], context)
    except InvalidTag as error:
        raise IntegrityError("Encrypted record failed authentication") from error


def _pack(raw: bytes) -> bytes:
    if len(raw) >= 128:
        compressed = zstd.ZstdCompressor(level=3).compress(raw)
        if len(compressed) < len(raw):
            return b"Z" + compressed
    return b"R" + raw


def _unpack(packed: bytes, limit: int) -> bytes:
    payload = packed[1:]
    if packed[:1] == b"R" and len(payload) <= limit:
        return payload
    if packed[:1] != b"Z":
        raise IntegrityError("Invalid record encoding or length")
    try:
        params = zstd.get_frame_parameters(payload)
        if not 0 < params.content_size <= limit or params.window_size > limit:
            raise IntegrityError("Out-of-bounds decompressed length")
        raw = zstd.ZstdDecompressor().decompress(
            payload, max_output_size=limit, allow_extra_data=False
        )
        if len(raw) != params.content_size:
            raise IntegrityError("Incomplete compressed record")
        return raw
    except zstd.ZstdError as error:
        raise IntegrityError("Invalid compressed record") from error


@dataclass(frozen=True, repr=False)
class Keys:
    repository: bytes
    _secret: bytes = field(repr=False)
    _ids: bytes = field(init=False)
    _objects: AESGCM = field(init=False)
    _manifests: AESGCM = field(init=False)
    _catalog: AESGCM = field(init=False)

    def __post_init__(self) -> None:
        if len(self.repository) != 16 or len(self._secret) != 32:
            raise IntegrityError("Invalid repository key length")

        def derive(label: bytes) -> bytes:
            return HKDF(
                algorithm=hashes.SHA256(), length=32, salt=self.repository, info=FORMAT + label
            ).derive(self._secret)

        object.__setattr__(self, "_ids", derive(b"content-ids"))
        object.__setattr__(self, "_objects", AESGCM(derive(b"objects")))
        object.__setattr__(self, "_manifests", AESGCM(derive(b"manifests")))
        object.__setattr__(self, "_catalog", AESGCM(derive(b"catalog")))

    @classmethod
    def generate(cls) -> "Keys":
        return cls(os.urandom(16), AESGCM.generate_key(bit_length=256))

    def wrap(self, password: str) -> bytes:
        check_password(password)
        salt = os.urandom(16)
        return salt + _seal(
            _wrapping_key(password, salt), self._secret, FORMAT + b"key/" + self.repository + salt
        )

    @classmethod
    def unlock(cls, repository: bytes, envelope: bytes, password: str) -> "Keys":
        if len(envelope) != ENVELOPE or len(repository) != 16:
            raise IntegrityError("Key envelope has an invalid length")
        check_password(password)
        salt = envelope[:16]
        try:
            secret = _open(
                _wrapping_key(password, salt), envelope[16:], FORMAT + b"key/" + repository + salt
            )
        except IntegrityError as error:
            raise UnlockError("Wrong passphrase or damaged key envelope") from error
        return cls(repository, secret)

    def identify(self, plain: bytes) -> bytes:
        return hmac.digest(self._ids, plain, "sha256")

    def encrypt_chunk(self, identifier: bytes, plain: bytes) -> bytes:
        if not 0 < len(plain) <= MAX_CHUNK:
            raise VaultError("Invalid chunk length")
        return _seal(self._objects, _pack(plain), FORMAT + b"chunk/" + self.repository + identifier)

    def decrypt_chunk(self, identifier: bytes, box: bytes) -> bytes:
        packed = _open(self._objects, box, FORMAT + b"chunk/" + self.repository + identifier)
        plain = _unpack(packed, MAX_CHUNK)
        if not plain or not hmac.compare_digest(identifier, self.identify(plain)):
            raise IntegrityError("Chunk does not match its address")
        return plain

    def encrypt_manifest(self, identifier: bytes, raw: bytes) -> bytes:
        if len(raw) > MAX_MANIFEST:
            raise VaultError("Snapshot manifest exceeds 64 MiB")
        return _seal(
            self._manifests, _pack(raw), FORMAT + b"manifest/" + self.repository + identifier
        )

    def decrypt_manifest(self, identifier: bytes, box: bytes) -> bytes:
        return _unpack(
            _open(self._manifests, box, FORMAT + b"manifest/" + self.repository + identifier),
            MAX_MANIFEST,
        )

    def encrypt_catalog(self, raw: bytes, envelope: bytes) -> bytes:
        if len(raw) > MAX_CATALOG:
            raise VaultError("Catalog exceeds 8 MiB")
        context = FORMAT + b"catalog/" + self.repository + hashlib.sha256(envelope).digest()
        return _seal(self._catalog, _pack(raw), context)

    def decrypt_catalog(self, box: bytes, envelope: bytes) -> bytes:
        context = FORMAT + b"catalog/" + self.repository + hashlib.sha256(envelope).digest()
        return _unpack(_open(self._catalog, box, context), MAX_CATALOG)
