"""localhost resolves to ::1 first on Windows; a closed ::1 port costs up to 2 s per connection, so the editor listens there too."""
import socket

import doradeck_edit as ed
from test_start_clean import _server, _state


def test_same_handler_answers_on_ipv6_loopback(tmp_path):
    srv, _ = _server(tmp_path, _state())
    srv6 = ed.listen_ipv6(srv, srv.server_address[1])
    if srv6 is None:  # no IPv6 loopback on this machine
        srv.shutdown()
        return
    assert srv6.RequestHandlerClass is srv.RequestHandlerClass
    with socket.create_connection(("::1", srv.server_address[1]), timeout=2) as c:
        c.sendall(b"GET /api/maps HTTP/1.0\r\nHost: localhost:%d\r\n\r\n" % srv.server_address[1])
        assert c.recv(64).startswith(b"HTTP/")
    srv6.shutdown(); srv.shutdown()
