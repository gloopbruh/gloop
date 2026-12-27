"""Only one Gloop may run per PC. A second copy would join calls and answer every message twice."""
import logging
import socket

log = logging.getLogger("gloop")
ALREADY_RUNNING = 3  # start.bat stops its restart loop on this exit code


def single_instance(port: int = 47832) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError:
        sock.close()
        log.error("Another Gloop is already running on this PC. Closing this one.")
        raise SystemExit(ALREADY_RUNNING)
    sock.listen(1)
    return sock  # keep the reference: the port stays held while the bot runs
