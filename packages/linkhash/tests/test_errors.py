"""One base for every error the library defines: each caught as a LinkHashError, and as the built-in class it always
was."""

from linkhash.core import DuplicateKeyError, InvalidRecordSignature, LinkHashError
from linkhash.core.errors import EngineUnavailable, IntegrationError, PolicyServiceError
from linkhash.core.signers import SignerRefused, SignerUnavailable


def test_every_error_the_library_defines_is_caught_as_one_and_as_what_it_always_was():
    errors = (DuplicateKeyError, InvalidRecordSignature, SignerRefused, SignerUnavailable, PolicyServiceError,
              EngineUnavailable, IntegrationError)  # fmt: skip
    assert all(issubclass(e, LinkHashError) for e in errors)
    assert issubclass(DuplicateKeyError, ValueError)  # code that caught the built-in class still does
    assert all(issubclass(e, RuntimeError) for e in (PolicyServiceError, EngineUnavailable, IntegrationError))
    assert not issubclass(LinkHashError, ValueError | RuntimeError)
