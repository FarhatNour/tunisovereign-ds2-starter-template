"""
Tunisian Governorate Telemetry & Anomaly Simulator (Track 1: TunicChain-Sovereign)

- Diurnal moisture / temperature cycles plus a pump-schedule flow pattern per governorate.
- Reproducible: same --seed gives the same data. Anomaly injection is explicit and labelled
  (label=1) so the ML module can compute Precision / Recall / F1.
- Streams HMAC-signed packets to the Django gRPC service (client-streaming RPC).

Usage (from the repo root):
    python simulator/tunisian_simulator.py                       # dry run, prints a summary
    python simulator/tunisian_simulator.py --target localhost:50051
    python simulator/tunisian_simulator.py --out data/telemetry.json
"""
import argparse
import json
import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from grpc_service.signing import sign_packet  # noqa: E402

GOVERNORATE_NODES = [
    {"node_code": "KAS-SBEITLA-PLOT-04", "governorate": "Kasserine", "base_moisture": 54.0, "base_temp": 27.0},
    {"node_code": "SBZ-REGUEB-PLOT-02", "governorate": "Sidi_Bouzid", "base_moisture": 52.0, "base_temp": 28.5},
    {"node_code": "GAF-METLAOUI-NODE-01", "governorate": "Gafsa", "base_moisture": 49.0, "base_temp": 30.0},
    {"node_code": "KAI-CHERARDA-PLOT-07", "governorate": "Kairouan", "base_moisture": 55.0, "base_temp": 27.5},
    {"node_code": "TOZ-NEFTA-OASIS-03", "governorate": "Tozeur", "base_moisture": 48.0, "base_temp": 32.0},
]
ANOMALY_GOVERNORATE = "Kasserine"
DEFAULT_START = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)


def generate_packets(hours=24, inject_anomaly_at_hour=14, seed=42, start=DEFAULT_START):
    """Return a list of metric packets (MOISTURE, TEMP, FLOW per node per hour)."""
    rng = random.Random(seed)
    packets = []
    for h in range(hours):
        ts = start + timedelta(hours=h)
        hour_of_day = h % 24
        for node in GOVERNORATE_NODES:
            moisture = node["base_moisture"] + 5.0 * math.sin(2 * math.pi * h / 24.0) + rng.uniform(-1.5, 1.5)
            temp = node["base_temp"] - 4.5 * math.cos(2 * math.pi * h / 24.0) + rng.uniform(-0.8, 0.8)
            # pumps run in two windows (dawn and evening) -> diurnal flow matching the pump schedule
            pumping = 5 <= hour_of_day < 9 or 17 <= hour_of_day < 21
            flow = (150.0 if pumping else 20.0) + rng.uniform(-6.0, 6.0)

            label = 0
            if (inject_anomaly_at_hour is not None and node["governorate"] == ANOMALY_GOVERNORATE
                    and h in (inject_anomaly_at_hour, inject_anomaly_at_hour + 1)):
                moisture -= 24.5   # pipe burst / theft: moisture collapses
                temp += 9.5        # Sirocco heat
                flow += 80.0
                label = 1

            for metric, value in (("MOISTURE", moisture), ("TEMP", temp), ("FLOW", flow)):
                iso = ts.isoformat()
                value = round(max(0.0, value) if metric != "TEMP" else value, 2)
                packets.append({
                    "hour": h, "node_code": node["node_code"], "governorate": node["governorate"],
                    "metric_type": metric, "value": value, "iso_timestamp": iso, "label": label,
                    "signature_hmac": sign_packet(node["node_code"], node["governorate"], metric, value, iso),
                })
    return packets


def stream_to_grpc(packets, target="localhost:50051", delay=0.0):
    """Send the packets through the client-streaming StreamTelemetry RPC."""
    import time
    import grpc
    from grpc_service import tunisovereign_pb2 as pb2, tunisovereign_pb2_grpc as pb2_grpc

    def gen():
        for p in packets:
            if delay:
                time.sleep(delay)
            yield pb2.TelemetryPacket(
                node_code=p["node_code"], governorate=p["governorate"], metric_type=p["metric_type"],
                value=p["value"], iso_timestamp=p["iso_timestamp"], signature_hmac=p["signature_hmac"])

    with grpc.insecure_channel(target) as channel:
        return pb2_grpc.TelemetryIngestServiceStub(channel).StreamTelemetry(gen())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--anomaly-hour", type=int, default=14, help="-1 disables the injected anomaly")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--target", help="gRPC host:port, e.g. localhost:50051 (omit for a dry run)")
    ap.add_argument("--delay", type=float, default=0.0, help="seconds between packets (live demo effect)")
    ap.add_argument("--out", help="also write the packets to this JSON file (used by the ML module)")
    a = ap.parse_args()

    packets = generate_packets(a.hours, None if a.anomaly_hour < 0 else a.anomaly_hour, a.seed)
    anomalies = sum(p["label"] for p in packets)
    print(f"Generated {len(packets)} signed packets ({len(GOVERNORATE_NODES)} nodes, {a.hours} h, "
          f"{anomalies} labelled anomalous, seed={a.seed})")
    if a.out:
        os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
        with open(a.out, "w") as fh:
            json.dump(packets, fh)
        print(f"Wrote {a.out}")
    if a.target:
        ack = stream_to_grpc(packets, a.target, a.delay)
        print(f"gRPC ack -> accepted={ack.accepted_count} rejected={ack.rejected_count} "
              f"anomaly_triggered={ack.anomaly_triggered} thread={ack.agent_thread_id or '-'}")


if __name__ == "__main__":
    main()
