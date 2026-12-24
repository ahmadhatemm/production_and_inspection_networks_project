"""Benchmark mode: sends test records at a fixed rate, checks every answer, and calculates the results.

run_benchmark() goes through the whole test matrix. run_one() does one run. The protocols are in bench_links.py.
All times come from one clock on the gateway (time.perf_counter), never from two devices.
"""
from __future__ import annotations

import csv
import math
import os
import random
import statistics
import time

from . import serialproto as sp

TRANSPORTS = ("serial", "tcp", "udp", "mqtt_qos0", "mqtt_qos1", "modbus")
FAULTS = ("none", "omit", "duplicate", "corrupt", "disconnect")
PAYLOADS = (16, 64, 128)            # bytes
RATES = (10, 50)                    # records per second

DEADLINE_S = 1.0                    # an answer slower than this is "late" and does not count as a success
FAULT_EVERY = 10                    # omit, duplicate, corrupt: every 10th record
OUTAGE_S = 2.0                      # disconnect: how long the link stays down

now = time.perf_counter


def make_payload(seq: int, size: int) -> bytes:
    """The project's rule: payload[i] = (seq + i) mod 256."""
    return bytes((seq + i) % 256 for i in range(size))


def run_one(link, test_id: int, size: int, rate: int, count: int, fault: str, stop) -> tuple[dict, list]:
    """Sends `count` records. Returns (results, [(seq, rtt_ms), ...]). `stop` is a threading.Event."""
    sent_at: dict[int, float] = {}      # seq -> time it was sent
    rtts: dict[int, float] = {}         # seq -> round-trip time in seconds, for every answered record
    corrupted = duplicates = out_of_order = late = 0
    highest_seq = -1
    last_answer = 0.0
    down_at = recovery_s = None         # for the disconnect test
    outage = 0.0

    def check(raw: bytes) -> None:
        """Looks at one answer and counts it as good, corrupted, duplicate, late or out of order."""
        nonlocal corrupted, duplicates, out_of_order, late, highest_seq, last_answer, recovery_s
        t = now()
        try:
            got_id, seq, payload = sp.atr_parse(raw)        # this checks the CRC
        except sp.AtrError:
            corrupted += 1
            return
        if got_id != test_id or seq not in sent_at:
            return                                          # a heartbeat, or an answer from an older run
        if payload != make_payload(seq, size):
            corrupted += 1
            return
        if seq in rtts:
            duplicates += 1
            return
        if seq < highest_seq:
            out_of_order += 1
        highest_seq = max(highest_seq, seq)
        rtts[seq] = t - sent_at[seq]
        last_answer = t
        if rtts[seq] > DEADLINE_S:
            late += 1
        if down_at is not None and recovery_s is None:
            recovery_s = t - down_at                        # first correct answer after the outage

    def receive_until(t_end: float) -> None:
        while True:
            raw = link.recv(max(0.0, t_end - now()))
            if raw is not None:
                check(raw)
            elif now() >= t_end:
                return

    transactions = getattr(link, "transactions", None)      # only Modbus counts them
    start = now()
    for seq in range(count):
        receive_until(start + seq / rate)                   # wait for this record's turn, receiving meanwhile
        if stop.is_set():
            raise RuntimeError("stopped by the operator")

        if fault == "disconnect" and seq == count // 2:
            down_at = now()
            link.close()
            time.sleep(OUTAGE_S)
            link.open()
            outage = now() - down_at
            start += outage                                 # continue at the same rate, without a burst

        record = sp.atr_build(test_id, seq, make_payload(seq, size))
        inject = seq % FAULT_EVERY == FAULT_EVERY // 2
        if fault == "omit" and inject:
            continue
        if fault == "corrupt" and inject:                   # damage one payload byte after the CRC was calculated
            record = record[:8] + bytes([record[8] ^ 0xFF]) + record[9:]
        sent_at[seq] = now()
        link.send(record)
        if fault == "duplicate" and inject:
            link.send(record)
    receive_until(now() + DEADLINE_S)                       # the last answers

    # ---- results ----
    ms = [rtts[seq] * 1000 for seq in sorted(rtts)]
    good = len(rtts) - late
    times = list(sent_at.values())
    send_time = times[-1] - times[0] - outage if len(times) > 1 else 0.0
    total_time = last_answer - times[0] - outage if rtts else 0.0

    def rounded(x):
        return None if x is None else round(x, 3)

    result = {
        "payload_bytes": size, "requested_rate": rate, "fault": fault, "count": count,
        "achieved_rate": rounded((len(times) - 1) / send_time) if send_time > 0 else None,
        "avg_latency_ms": rounded(statistics.mean(ms)) if ms else None,
        "median_latency_ms": rounded(statistics.median(ms)) if ms else None,
        "p95_latency_ms": rounded(sorted(ms)[math.ceil(0.95 * len(ms)) - 1]) if ms else None,
        "max_latency_ms": rounded(max(ms)) if ms else None,
        "stdev_ms": rounded(statistics.stdev(ms)) if len(ms) > 1 else None,
        # jitter: the average change from one round-trip time to the next
        "jitter_ms": rounded(statistics.mean(abs(a - b) for a, b in zip(ms, ms[1:]))) if len(ms) > 1 else None,
        "goodput_bytes_s": rounded(good * size / total_time) if total_time > 0 else None,
        "throughput_pps": rounded(good / total_time) if total_time > 0 else None,
        "success_pct": rounded(100 * good / count),
        "dropped": count - len(rtts), "corrupted": corrupted, "duplicates": duplicates,
        "out_of_order": out_of_order, "late": late,
        "recovery_s": rounded(recovery_s),
        "modbus_transactions": None if transactions is None else link.transactions - transactions,
    }
    return result, [(seq, rounded(rtts[seq] * 1000) if seq in rtts else None) for seq in range(count)]


def run_benchmark(make_link, spec: dict, folder: str, on_result, stop) -> None:
    """Runs every condition of the test matrix and writes two CSV files.

    make_link(transport) returns a link from bench_links.py. on_result(result) is called after each run.
    If one protocol fails, the others still run. The errors are raised together at the end.
    """
    transports = TRANSPORTS if spec["transport"] == "all" else (spec["transport"],)
    os.makedirs(folder, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    test_id = random.randint(1, 30000)                      # 0 means production traffic
    errors = []

    with open(os.path.join(folder, f"bench_{stamp}_summary.csv"), "w", newline="") as f_summary, \
         open(os.path.join(folder, f"bench_{stamp}_raw.csv"), "w", newline="") as f_raw:
        summary, raw = csv.writer(f_summary), csv.writer(f_raw)
        raw.writerow(["test_id", "transport", "payload_bytes", "requested_rate", "repetition", "fault", "seq", "rtt_ms"])
        header_written = False

        for transport in transports:
            link = None
            try:
                link = make_link(transport)
                link.open()
                for size in PAYLOADS:
                    for rate in RATES:
                        for repetition in range(1, spec["repetitions"] + 1):
                            test_id += 1
                            numbers, rows = run_one(link, test_id, size, rate, spec["count"], spec["fault"], stop)
                            result = {"test_id": test_id, "transport": transport, "repetition": repetition, **numbers}
                            if not header_written:
                                summary.writerow(result.keys())
                                header_written = True
                            summary.writerow(result.values())
                            for seq, rtt in rows:
                                raw.writerow([test_id, transport, size, rate, repetition, spec["fault"], seq, rtt])
                            f_summary.flush()               # keep what was measured even if a later run fails
                            f_raw.flush()
                            on_result(result)
            except Exception as e:
                errors.append(f"{transport}: {e}")
            finally:
                try:
                    link.close()
                except Exception:                           # it was never opened, or is already closed
                    pass
            if stop.is_set():
                break
    if errors:
        raise RuntimeError("; ".join(errors))
