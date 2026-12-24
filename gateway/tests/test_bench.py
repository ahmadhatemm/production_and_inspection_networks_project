"""Benchmark mode against the mock boards: every fault test must be counted correctly.

    python -m unittest tests.test_bench        (about 20 seconds)
"""
import threading
import unittest

from gw.bench import run_one
from gw.bench_links import ModbusLink, TcpLink, UdpLink
from tests import mock_boards as mock

for target, args in ((mock.tcp_server, (6101, mock.framed(mock.FrameDecoder, mock.frame_encode))),
                     (mock.udp, (6102,)), (mock.tcp_server, (6103, mock.modbus))):
    threading.Thread(target=target, args=args, daemon=True).start()


class TestBench(unittest.TestCase):
    def run_fault(self, fault: str) -> list:
        """20 records on each protocol. Records 5 and 15 get the fault."""
        results = []
        for test_id, link in enumerate((TcpLink("127.0.0.1", 6101), UdpLink("127.0.0.1", 6102),
                                        ModbusLink("127.0.0.1", 6103)), start=1):
            link.open()
            results.append(run_one(link, test_id, 16, 50, 20, fault, threading.Event())[0])
            link.close()
        return results

    def test_normal(self):
        for r in self.run_fault("none"):
            self.assertEqual((r["success_pct"], r["dropped"], r["duplicates"]), (100, 0, 0))

    def test_omitted_and_corrupted_records_are_missing(self):
        for fault in ("omit", "corrupt"):
            for r in self.run_fault(fault):
                self.assertEqual((r["success_pct"], r["dropped"]), (90, 2))

    def test_duplicates_are_counted_once(self):
        for r in self.run_fault("duplicate"):
            self.assertEqual((r["success_pct"], r["duplicates"]), (100, 2))

    def test_modbus_refusal_is_reported_and_transactions_are_counted(self):
        link = ModbusLink("127.0.0.1", 6103)
        link.open()
        r = run_one(link, 9, 16, 50, 20, "corrupt", threading.Event())[0]
        link.close()
        # a silent refusal would block the sender for 1 s per bad record and pull the rate far below 50/s
        self.assertGreater(r["achieved_rate"], 40)
        self.assertGreaterEqual(r["modbus_transactions"], 40)       # one write and at least one read each

    def test_recovery_after_disconnect(self):
        for r in self.run_fault("disconnect"):
            self.assertGreaterEqual(r["recovery_s"], 2.0)       # the link is down for 2 s
            self.assertLess(r["recovery_s"], 3.0)


if __name__ == "__main__":
    unittest.main()
