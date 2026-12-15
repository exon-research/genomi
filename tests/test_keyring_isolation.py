"""Exercise the default credential boundary without submitting a secret."""

import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import keyring
from keyring.backends.fail import Keyring

from genomi.lab.native_keyring import (
    NativeKeyringUnavailableError,
    resolve_native_keyring_backend,
)


class KeyringIsolationTests(unittest.TestCase):
    def test_native_store_is_unavailable_even_with_a_cleared_environment(self) -> None:
        with patch.dict(os.environ, clear=True):
            self.assertIsInstance(keyring.get_keyring(), Keyring)
            with self.assertRaises(NativeKeyringUnavailableError):
                resolve_native_keyring_backend()

    def test_child_process_uses_the_disabled_backend_without_importing_tests(
        self,
    ) -> None:
        self.assertEqual(
            os.environ.get("PYTHON_KEYRING_BACKEND"), "keyring.backends.fail.Keyring"
        )
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import keyring; print(type(keyring.get_keyring()).__module__)",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), "keyring.backends.fail")
