"""Keep the test runner and its subprocesses off the user's credential store."""

import os

import keyring
from keyring.backends.fail import Keyring

# Children inherit the backend selection. Pin it in this process too, even
# when a test temporarily clears os.environ or a plugin already chose a backend.
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
keyring.set_keyring(Keyring())
