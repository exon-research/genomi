"""Shared test setup."""

import os

# Tests never read or write the keyring of the machine they run on.
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
