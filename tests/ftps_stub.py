"""Local explicit-FTPS server for tests/test_media_ingest.sh (pyftpdlib + pyOpenSSL, run through uv).

Usage: ftps_stub.py <root dir> <port> <cert+key pem> <password file> [cut bytes] [late bytes]
User "tester", password from the file. With cut bytes > 0 every upload data connection is closed after
that many bytes, as home routers cut long FTPS transfers; the client has to resume (APPE). With late bytes > 0
each cut session appends that many bytes to its file 2 seconds later, as a FRITZ!Box cut session flushes late.
Like a FRITZ!Box it reads file names as Latin-1 until the client sends "OPTS UTF8 ON" and always lists them as UTF-8.
Writes "ready" to stdout once it listens.
"""

import os
import sys
import threading
from pathlib import Path

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import TLS_DTPHandler, TLS_FTPHandler
from pyftpdlib.servers import FTPServer


def main() -> None:
    root, port, pem, pw_file = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
    cut = int(sys.argv[5]) if len(sys.argv) > 5 else 0
    late = int(sys.argv[6]) if len(sys.argv) > 6 else 0

    def append_late(path: str) -> None:
        with open(path, "ab") as f:
            f.write(os.urandom(late))
    password = Path(pw_file).read_text(encoding="utf-8").rstrip("\n")

    class CutDTP(TLS_DTPHandler):
        # DTPHandler binds handle_read_event to its own handle_read, so the hook goes here
        def handle_read_event(self) -> None:
            super().handle_read_event()
            if cut and self.receive and self.tot_bytes_received >= cut:
                path = getattr(self.file_obj, "name", None)
                self.close()
                if late and isinstance(path, str):
                    threading.Timer(2.0, append_late, (path,)).start()

    class Latin1UntilOptsHandler(TLS_FTPHandler):
        names_utf8 = False

        def decode(self, data: bytes) -> str:
            return data.decode("utf-8" if self.names_utf8 else "latin-1", self.unicode_errors)

        def ftp_OPTS(self, line: str) -> None:
            if line.upper() == "UTF8 ON":
                self.names_utf8 = True
                self.respond("200 UTF8 set to on")
            else:
                super().ftp_OPTS(line)

    authorizer = DummyAuthorizer()
    authorizer.add_user("tester", password, root, perm="elradfmwMT")
    handler = Latin1UntilOptsHandler
    handler.certfile = pem
    handler.authorizer = authorizer
    handler.tls_control_required = True
    handler.tls_data_required = True
    handler.dtp_handler = CutDTP
    handler.passive_ports = list(range(port + 1, port + 40))
    handler.banner = "test ftps"
    server = FTPServer(("127.0.0.1", port), handler)
    print("ready", flush=True)
    server.serve_forever(timeout=0.5)


if __name__ == "__main__":
    main()
