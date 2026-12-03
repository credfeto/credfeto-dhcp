#!/usr/bin/env python3
"""Send one command to kea-dhcp4's control socket and print the answer.

Usage: keactl.py <command> [arguments-json]
Exit code 0 when Kea answers with result 0, 1 otherwise.
Also importable: send(command, arguments) returns the decoded answer.
"""

import json
import socket
import sys

CONTROL_SOCKET = "/run/kea/kea4-ctrl-socket"


def send(command, arguments=None, path=CONTROL_SOCKET, timeout=10):
    """Send command (with optional arguments) and return Kea's answer."""
    request = {"command": command}
    if arguments is not None:
        request["arguments"] = arguments
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        conn.sendall(json.dumps(request).encode("utf-8"))
        chunks = []
        while True:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
            try:
                return json.loads(b"".join(chunks).decode("utf-8"))
            except ValueError:
                continue
    return json.loads(b"".join(chunks).decode("utf-8"))


def main(argv):
    """Command line entry point."""
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    arguments = json.loads(argv[2]) if len(argv) > 2 else None
    try:
        answer = send(argv[1], arguments)
    except (OSError, ValueError) as error:
        print(f"keactl: {error}", file=sys.stderr)
        return 1
    print(json.dumps(answer, indent=2))
    if isinstance(answer, list):
        answer = answer[0] if answer else {}
    return 0 if answer.get("result") == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
