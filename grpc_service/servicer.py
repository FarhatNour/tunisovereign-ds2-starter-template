"""
TelemetryIngestService servicer (business logic).

- StreamTelemetry: client-streaming RPC. Each packet is HMAC-verified, validated,
  and persisted as a TelemetryReading (ingestion_protocol="gRPC").
- TriggerUrgentAudit: unary RPC that runs the agent loop on a node's latest readings.

Requires Django to be configured (server.py does it; tests already have it).
"""
import hmac
import logging
from datetime import datetime, timezone

from django.db import close_old_connections
from django.utils.dateparse import parse_datetime

from . import tunisovereign_pb2 as pb2
from . import tunisovereign_pb2_grpc as pb2_grpc
from .signing import sign_packet

log = logging.getLogger("tunisovereign.grpc")

BATCH_SIZE = 200
MOISTURE_CRITICAL = 35.0  # Week 2 replaces this rule with the IsolationForest verdict


class TelemetryIngestServicer(pb2_grpc.TelemetryIngestServiceServicer):
    def __init__(self, agent_runner=None):
        # Injectable so tests / Week 3 can plug the real LangGraph loop.
        self.agent_runner = agent_runner or self._default_agent_runner

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _default_agent_runner(state: dict):
        from agent.langgraph_agent import run_sovereign_agent_loop
        return run_sovereign_agent_loop(state)

    @staticmethod
    def _agent_state(thread_id, node_code, text, moisture, temp, flow):
        return {
            "thread_id": thread_id, "node_code": node_code, "darja_input": text,
            "moisture_pct": float(moisture), "temp_c": float(temp), "flow_l_min": float(flow),
            "parsed_intent": {}, "anomaly_report": {}, "mcp_allocation": {},
            "zk_receipt": {}, "skills_trace": [], "final_explanation": "",
        }

    def _valid(self, packet, node_cache, metric_choices):
        from tunisovereign_core.models import ResourceNodePlot
        from tunisovereign_core.api_rest import METRIC_BOUNDS

        expected = sign_packet(packet.node_code, packet.governorate, packet.metric_type,
                               packet.value, packet.iso_timestamp)
        if not hmac.compare_digest(expected, packet.signature_hmac):
            return None, "bad signature"
        if packet.metric_type not in metric_choices:
            return None, "unknown metric"
        low, high = METRIC_BOUNDS[packet.metric_type]
        if not low <= packet.value <= high:
            return None, "value out of range"
        ts = parse_datetime(packet.iso_timestamp)
        if ts is None:
            return None, "bad timestamp"
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if packet.node_code not in node_cache:
            node_cache[packet.node_code] = ResourceNodePlot.objects.filter(node_code=packet.node_code).first()
        node = node_cache[packet.node_code]
        if node is None:
            return None, "unknown node"
        return (node, ts), ""

    # --------------------------------------------------------------------- RPCs
    def StreamTelemetry(self, request_iterator, context):
        from tunisovereign_core.models import TelemetryReading

        accepted = rejected = 0
        anomaly_triggered = False
        thread_id = ""
        buffer, node_cache = [], {}
        metric_choices = set(TelemetryReading.MetricType.values)
        try:
            for packet in request_iterator:
                ok, reason = self._valid(packet, node_cache, metric_choices)
                if ok is None:
                    rejected += 1
                    log.warning("rejected packet from %s: %s", packet.node_code, reason)
                    continue
                node, ts = ok
                buffer.append(TelemetryReading(
                    node=node, timestamp=ts, metric_type=packet.metric_type,
                    value=packet.value, ingestion_protocol="gRPC"))
                accepted += 1
                if len(buffer) >= BATCH_SIZE:
                    TelemetryReading.objects.bulk_create(buffer)
                    buffer = []
                if (packet.metric_type == TelemetryReading.MetricType.SOIL_MOISTURE
                        and packet.value < MOISTURE_CRITICAL and not anomaly_triggered):
                    anomaly_triggered = True
                    thread_id = f"grpc-auto-{packet.node_code}-{accepted}"
                    self._run_agent(thread_id, packet)
            if buffer:
                TelemetryReading.objects.bulk_create(buffer)
        finally:
            close_old_connections()
        return pb2.IngestAck(accepted_count=accepted, anomaly_triggered=anomaly_triggered,
                             agent_thread_id=thread_id, rejected_count=rejected)

    def _run_agent(self, thread_id, packet):
        """Best effort: ingestion must never fail because the agent did."""
        try:
            self.agent_runner(self._agent_state(
                thread_id, packet.node_code,
                f"Automated gRPC alert in {packet.governorate}: moisture dropped to {packet.value}%",
                packet.value, 36.5, 180.0))
        except Exception:  # noqa: BLE001
            log.exception("agent loop failed for %s", thread_id)

    def TriggerUrgentAudit(self, request, context):
        import grpc
        from tunisovereign_core.models import ResourceNodePlot, TelemetryReading

        try:
            node = ResourceNodePlot.objects.filter(node_code=request.node_code).first()
            if node is None:
                context.abort(grpc.StatusCode.NOT_FOUND, f"unknown node {request.node_code}")

            def latest(metric, default):
                r = (TelemetryReading.objects.filter(node=node, metric_type=metric)
                     .order_by("-timestamp").first())
                return r.value if r else default

            M = TelemetryReading.MetricType
            state = self._agent_state(
                f"grpc-urgent-{request.node_code}", request.node_code, request.reason,
                latest(M.SOIL_MOISTURE, 50.0), latest(M.TEMPERATURE, 30.0), latest(M.AQUIFER_FLOW, 150.0))
        finally:
            close_old_connections()
        try:
            res = self.agent_runner(state)
            return pb2.AuditResponse(status="VERIFIED_AND_ANCHORED",
                                     tx_hash=res.get("zk_receipt", {}).get("tx_hash", ""))
        except Exception as exc:  # noqa: BLE001
            log.exception("urgent audit failed")
            return pb2.AuditResponse(status=f"AGENT_UNAVAILABLE: {type(exc).__name__}", tx_hash="")
