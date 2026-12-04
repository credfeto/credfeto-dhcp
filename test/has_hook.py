#!/usr/bin/env python3
"""Exit 0 when a rendered kea-dhcp4.conf loads the named hook library.

Usage: has_hook.py <kea-dhcp4.conf> <library file name>
"""

import json
import sys


def main(path, library):
    """Return 0 if library is in the config's hooks-libraries, else 1."""
    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)
    libraries = [
        hook["library"] for hook in config["Dhcp4"].get("hooks-libraries", [])
    ]
    return 0 if library in libraries else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
