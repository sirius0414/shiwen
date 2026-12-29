"""OS credentials for services running on this host."""

import sys


def secure_backend():
    # Select a platform backend explicitly. Never fall back to a plaintext keyring.
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring

        return Keyring()
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        backend = WinVaultKeyring()
        backend.persist = "local machine"
        return backend
    from keyring.backends.SecretService import Keyring

    return Keyring()
