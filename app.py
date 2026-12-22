"""Start of the packaged one-file app. From source, use server.py."""

import os

import certifi

# The app carries its own list of certificate authorities: the one Python was built with is not on this computer.
os.environ.setdefault("SSL_CERT_FILE", certifi.where())

import server  # noqa: E402

if __name__ == "__main__":
    server.main()
