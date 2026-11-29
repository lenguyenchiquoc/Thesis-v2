"""
Unit test: OOB collector DNS hits carry the query type (2026-11-29). One fired canary is
usually TWO DNS hits (getaddrinfo asks for A and AAAA); without the type the log could not
show why. The core hit keys (token/kind/src/detail/ts) must stay unchanged.
"""

import os
import socket
import sys
import threading
import unittest
from socketserver import ThreadingUDPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from Server import oob_collector as oc


def dns_query(name: str, qtype: int) -> bytes:
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\x00"
    header = b"\x12\x34" + b"\x01\x00" + b"\x00\x01" + b"\x00\x00" * 3
    return header + qname + qtype.to_bytes(2, "big") + b"\x00\x01"


class TestQtypeName(unittest.TestCase):
    def test_known_and_unknown_types(self):
        self.assertEqual(oc._qtype_name(b"\x00\x01"), "A")
        self.assertEqual(oc._qtype_name(b"\x00\x1c"), "AAAA")
        self.assertEqual(oc._qtype_name(b"\x00\x41"), "HTTPS")
        self.assertEqual(oc._qtype_name(b"\x01\x00"), "TYPE256")
        self.assertEqual(oc._qtype_name(b"\x00"), "?")


class TestHitStoreExtra(unittest.TestCase):
    def test_extra_fields_added_core_keys_kept(self):
        store = oc.HitStore()
        store.record("tok1", "dns", "1.2.3.4", "tok1.oob.test", {"qtype": "AAAA"})
        store.record("tok1", "http", "1.2.3.4", "GET /tok1")
        h_dns, h_http = store.hits_for("tok1")
        self.assertEqual(h_dns["qtype"], "AAAA")
        for h in (h_dns, h_http):
            self.assertTrue({"token", "kind", "src", "detail", "ts"} <= set(h))
        self.assertNotIn("qtype", h_http)

    def test_extra_cannot_overwrite_core_keys(self):
        store = oc.HitStore()
        store.record("tok2", "dns", "1.2.3.4", "tok2.oob.test", {"token": "evil", "qtype": "A"})
        self.assertEqual(store.hits_for("tok2")[0]["token"], "tok2")


class TestDnsHandlerRecordsQtype(unittest.TestCase):
    def test_a_and_aaaa_queries_become_two_typed_hits(self):
        store = oc.HitStore()
        srv = ThreadingUDPServer(("127.0.0.1", 0), oc.make_dns_handler(store, "127.0.0.1"))
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(3)
                for qtype in (1, 28):
                    s.sendto(dns_query("abc123def456.oob.test", qtype), ("127.0.0.1", port))
                    s.recvfrom(512)            # handler answered -> hit already recorded
        finally:
            srv.shutdown()
            srv.server_close()
        hits = store.hits_for("abc123def456")
        self.assertEqual([h["qtype"] for h in hits], ["A", "AAAA"])
        self.assertTrue(all(h["kind"] == "dns" and h["detail"] == "abc123def456.oob.test" for h in hits))


if __name__ == "__main__":
    unittest.main(verbosity=2)
