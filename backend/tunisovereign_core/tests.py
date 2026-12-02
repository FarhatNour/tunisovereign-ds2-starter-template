import jwt
from django.urls import reverse
from rest_framework.test import APITestCase

from .models import (StakeholderUser, CooperativeUnit, ResourceNodePlot,
                     TelemetryReading, AnomalyAndForecastEvent)

Role = StakeholderUser.Role


class BaseAPITest(APITestCase):
    def setUp(self):
        self.kas_coop = CooperativeUnit.objects.create(name="GDA Sbeitla", governorate="Kasserine", daily_quota_limit=4200)
        self.gaf_coop = CooperativeUnit.objects.create(name="GDA Metlaoui", governorate="Gafsa", daily_quota_limit=3800)
        self.farmer = self.make_user("farmer", Role.COOP_MEMBER, "Kasserine")
        self.auditor = self.make_user("auditor", Role.REGIONAL_AUDITOR, "Kasserine")
        self.admin = self.make_user("admin", Role.NATIONAL_ADMIN, "Tunis")
        self.node = ResourceNodePlot.objects.create(coop=self.kas_coop, owner=self.farmer, node_code="KAS-01", crop_or_sector_type="olive")
        self.far_node = ResourceNodePlot.objects.create(coop=self.gaf_coop, owner=self.admin, node_code="GAF-01", crop_or_sector_type="date")

    def make_user(self, name, role, gov):
        return StakeholderUser.objects.create_user(username=name, password="S3cure-pass!x", role=role, governorate=gov)

    def login(self, name):
        r = self.client.post(reverse("login"), {"username": name, "password": "S3cure-pass!x"})
        self.assertEqual(r.status_code, 200, r.content)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        return r.data


class AuthTests(BaseAPITest):
    def test_register_forces_coop_member_role(self):
        r = self.client.post(reverse("register"), {
            "username": "new", "password": "Tr0ub4dor&3-long", "governorate": "Gafsa",
            "role": "NATIONAL_ADMIN"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(StakeholderUser.objects.get(username="new").role, Role.COOP_MEMBER)

    def test_register_rejects_weak_password_and_bad_wallet(self):
        r = self.client.post(reverse("register"), {"username": "x", "password": "123"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post(reverse("register"), {"username": "y", "password": "Tr0ub4dor&3-long", "wallet_address": "bad"})
        self.assertEqual(r.status_code, 400)

    def test_login_token_embeds_claims(self):
        tokens = self.login("auditor")
        claims = jwt.decode(tokens["access"], options={"verify_signature": False})
        self.assertEqual(claims["role"], "REGIONAL_AUDITOR")
        self.assertEqual(claims["governorate"], "Kasserine")
        self.assertIn("wallet_address", claims)

    def test_refresh(self):
        tokens = self.login("farmer")
        r = self.client.post(reverse("token-refresh"), {"refresh": tokens["refresh"]})
        self.assertEqual(r.status_code, 200)
        self.assertIn("access", r.data)

    def test_unauthenticated_is_401(self):
        self.assertEqual(self.client.get("/api/v1/cooperatives/").status_code, 401)


class RBACTests(BaseAPITest):
    def test_coop_member_sees_only_own_governorate(self):
        self.login("farmer")
        r = self.client.get("/api/v1/cooperatives/")
        self.assertEqual([c["governorate"] for c in r.data["results"]], ["Kasserine"])

    def test_auditor_sees_all(self):
        self.login("auditor")
        self.assertEqual(self.client.get("/api/v1/cooperatives/").data["count"], 2)

    def test_only_admin_can_write_cooperatives(self):
        payload = {"name": "New", "governorate": "Kairouan", "daily_quota_limit": 100}
        self.login("farmer")
        self.assertEqual(self.client.post("/api/v1/cooperatives/", payload).status_code, 403)
        self.login("admin")
        self.assertEqual(self.client.post("/api/v1/cooperatives/", payload).status_code, 201)

    def test_anomalies_forbidden_for_coop_member(self):
        self.login("farmer")
        self.assertEqual(self.client.get("/api/v1/anomalies/").status_code, 403)
        self.login("auditor")
        self.assertEqual(self.client.get("/api/v1/anomalies/").status_code, 200)


class TelemetryTests(BaseAPITest):
    def post_reading(self, node, **kw):
        body = {"node": node.id, "timestamp": "2026-11-20T10:00:00Z", "metric_type": "MOISTURE", "value": 50.0}
        body.update(kw)
        return self.client.post("/api/v1/telemetry/", body)

    def test_create_marks_protocol_rest(self):
        self.login("farmer")
        r = self.post_reading(self.node)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(TelemetryReading.objects.get().ingestion_protocol, "REST")

    def test_rejects_implausible_value(self):
        self.login("farmer")
        self.assertEqual(self.post_reading(self.node, value=140).status_code, 400)

    def test_coop_member_cannot_write_outside_governorate(self):
        self.login("farmer")
        self.assertEqual(self.post_reading(self.far_node).status_code, 400)

    def test_filtering(self):
        self.login("admin")
        self.post_reading(self.node)
        self.post_reading(self.node, metric_type="TEMP", value=30)
        r = self.client.get("/api/v1/telemetry/?metric_type=TEMP")
        self.assertEqual(r.data["count"], 1)

    def test_readings_are_immutable(self):
        self.login("admin")
        rid = self.post_reading(self.node).data["id"]
        self.assertEqual(self.client.delete(f"/api/v1/telemetry/{rid}/").status_code, 405)


class DarjaIntentTests(BaseAPITest):
    def test_requires_auth_and_validates(self):
        self.assertEqual(self.client.post("/api/v1/darja-intent/", {}).status_code, 401)
        self.login("farmer")
        r = self.client.post("/api/v1/darja-intent/", {"darja_input": "x", "moisture_pct": 500})
        self.assertEqual(r.status_code, 400)


# ============================================================================
# gRPC ingestion (real in-process server on an ephemeral port)
# ============================================================================
import grpc
from concurrent import futures
from django.test import TransactionTestCase

from grpc_service import tunisovereign_pb2 as pb2, tunisovereign_pb2_grpc as pb2_grpc
from grpc_service.servicer import TelemetryIngestServicer
from grpc_service.signing import sign_packet
from simulator.tunisian_simulator import generate_packets, GOVERNORATE_NODES


class GrpcIngestionTests(TransactionTestCase):
    def setUp(self):
        owner = StakeholderUser.objects.create_user(username="o", password="x" * 12, role=Role.COOP_MEMBER)
        for n in GOVERNORATE_NODES:
            coop, _ = CooperativeUnit.objects.get_or_create(
                name=f"GDA {n['governorate']}", governorate=n["governorate"], defaults={"daily_quota_limit": 4000})
            ResourceNodePlot.objects.create(coop=coop, owner=owner, node_code=n["node_code"], crop_or_sector_type="olive")
        self.agent_calls = []
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        pb2_grpc.add_TelemetryIngestServiceServicer_to_server(
            TelemetryIngestServicer(agent_runner=lambda st: self.agent_calls.append(st) or
                                    {"zk_receipt": {"tx_hash": "0xabc"}}), self.server)
        port = self.server.add_insecure_port("localhost:0")
        self.server.start()
        self.channel = grpc.insecure_channel(f"localhost:{port}")
        self.stub = pb2_grpc.TelemetryIngestServiceStub(self.channel)

    def tearDown(self):
        self.channel.close()
        self.server.stop(0)

    def stream(self, packets):
        return self.stub.StreamTelemetry(iter([pb2.TelemetryPacket(
            node_code=p["node_code"], governorate=p["governorate"], metric_type=p["metric_type"],
            value=p["value"], iso_timestamp=p["iso_timestamp"], signature_hmac=p["signature_hmac"])
            for p in packets]))

    def test_stream_persists_readings_with_grpc_protocol(self):
        packets = generate_packets(hours=6, inject_anomaly_at_hour=None)
        ack = self.stream(packets)
        self.assertEqual(ack.accepted_count, len(packets))
        self.assertEqual(ack.rejected_count, 0)
        self.assertFalse(ack.anomaly_triggered)
        self.assertEqual(TelemetryReading.objects.count(), len(packets))
        self.assertEqual(set(TelemetryReading.objects.values_list("ingestion_protocol", flat=True)), {"gRPC"})

    def test_injected_anomaly_triggers_agent_once(self):
        ack = self.stream(generate_packets(hours=24, inject_anomaly_at_hour=14))
        self.assertTrue(ack.anomaly_triggered)
        self.assertTrue(ack.agent_thread_id.startswith("grpc-auto-KAS-"))
        self.assertEqual(len(self.agent_calls), 1)

    def test_bad_signature_and_unknown_node_are_rejected(self):
        good = generate_packets(hours=1, inject_anomaly_at_hour=None)[0]
        forged = dict(good, value=10.0)  # signature no longer matches
        ghost_sig = sign_packet("GHOST-01", "Kasserine", "MOISTURE", 50.0, good["iso_timestamp"])
        ghost = dict(good, node_code="GHOST-01", value=50.0, signature_hmac=ghost_sig)
        ack = self.stream([good, forged, ghost])
        self.assertEqual((ack.accepted_count, ack.rejected_count), (1, 2))

    def test_urgent_audit(self):
        ok = self.stub.TriggerUrgentAudit(pb2.AuditRequest(node_code=GOVERNORATE_NODES[0]["node_code"], reason="leak"))
        self.assertEqual((ok.status, ok.tx_hash), ("VERIFIED_AND_ANCHORED", "0xabc"))
        with self.assertRaises(grpc.RpcError) as ctx:
            self.stub.TriggerUrgentAudit(pb2.AuditRequest(node_code="GHOST", reason="x"))
        self.assertEqual(ctx.exception.code(), grpc.StatusCode.NOT_FOUND)

    def test_agent_failure_does_not_break_ingestion(self):
        self.server.stop(0)
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
        def boom(_): raise RuntimeError("agent down")
        pb2_grpc.add_TelemetryIngestServiceServicer_to_server(TelemetryIngestServicer(agent_runner=boom), self.server)
        port = self.server.add_insecure_port("localhost:0"); self.server.start()
        self.stub = pb2_grpc.TelemetryIngestServiceStub(grpc.insecure_channel(f"localhost:{port}"))
        ack = self.stream(generate_packets(hours=24, inject_anomaly_at_hour=14))
        self.assertTrue(ack.anomaly_triggered)
        self.assertGreater(TelemetryReading.objects.count(), 0)


# ============================================================================
# GraphQL gateway
# ============================================================================
import json
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .models import AgentLoopExecution, OnChainZKReceipt

TREE_QUERY = """
{ cooperatives { name governorate
    nodes { nodeCode
      latestAnomalies { severity anomalyType }
      agentExecutions { threadId zkReceipt { txHash isVerifiedOnChain } } } } }
"""


class GraphQLTests(BaseAPITest):
    def gql(self, query, **variables):
        r = self.client.post("/graphql/", data=json.dumps({"query": query, "variables": variables}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def add_chain(self, node, n_anomalies=12):
        for i in range(n_anomalies):
            AnomalyAndForecastEvent.objects.create(node=node, anomaly_type="LEAK", severity="MEDIUM",
                                                   isolation_forest_score=-0.1 * i)
        ex = AgentLoopExecution.objects.create(node=node, thread_id=f"t-{node.node_code}",
                                               trigger_source="gRPC_Anomaly", final_recommendation="ok",
                                               confidence_score=0.9)
        OnChainZKReceipt.objects.create(agent_execution=ex, zk_commitment_hash="0x" + node.node_code.ljust(64, "0"),
                                        tx_hash="0xtx" + node.node_code.ljust(62, "0"), block_number=1)

    def test_requires_jwt(self):
        out = self.gql("{ cooperatives { name } }")
        self.assertIn("errors", out)
        self.assertIsNone(out["data"])

    def test_auditor_gets_full_tree_in_one_roundtrip(self):
        self.add_chain(self.node)
        self.login("auditor")
        out = self.gql(TREE_QUERY)
        self.assertNotIn("errors", out, out)
        kas = next(c for c in out["data"]["cooperatives"] if c["governorate"] == "Kasserine")
        node = kas["nodes"][0]
        self.assertEqual(len(node["latestAnomalies"]), 10)          # capped at the 10 latest
        self.assertTrue(node["agentExecutions"][0]["zkReceipt"]["txHash"].startswith("0xtx"))

    def test_no_n_plus_one(self):
        """Query count must not grow with the number of nodes/executions."""
        self.add_chain(self.node)
        self.login("auditor")
        with CaptureQueriesContext(connection) as few:
            self.gql(TREE_QUERY)
        for i in range(8):
            extra = ResourceNodePlot.objects.create(coop=self.kas_coop, owner=self.farmer,
                                                    node_code=f"KAS-X{i}", crop_or_sector_type="olive")
            self.add_chain(extra, 3)
        with CaptureQueriesContext(connection) as many:
            out = self.gql(TREE_QUERY)
        kas = next(c for c in out["data"]["cooperatives"] if c["governorate"] == "Kasserine")
        self.assertEqual(len(kas["nodes"]), 9)
        self.assertEqual(len(many), len(few), "query count grew with data -> N+1")

    def test_coop_member_scoped_and_blind_to_anomalies(self):
        self.add_chain(self.node)
        self.login("farmer")
        out = self.gql(TREE_QUERY)
        self.assertEqual([c["governorate"] for c in out["data"]["cooperatives"]], ["Kasserine"])
        node = out["data"]["cooperatives"][0]["nodes"][0]
        self.assertEqual(node["latestAnomalies"], [])
        self.assertEqual(node["agentExecutions"], [])

    def test_zk_receipts_query_is_scoped(self):
        far_ex = AgentLoopExecution.objects.create(node=self.far_node, thread_id="far", trigger_source="x",
                                                   final_recommendation="ok", confidence_score=0.5)
        OnChainZKReceipt.objects.create(agent_execution=far_ex, zk_commitment_hash="0x" + "f" * 64,
                                        tx_hash="0x" + "e" * 64, block_number=2)
        self.add_chain(self.node)
        self.login("farmer")
        mine = self.gql("{ zkReceipts { txHash } }")["data"]["zkReceipts"]
        self.assertEqual(len(mine), 1)
        self.login("auditor")
        self.assertEqual(len(self.gql("{ zkReceipts { txHash } }")["data"]["zkReceipts"]), 2)

    def test_latest_telemetry(self):
        TelemetryReading.objects.create(node=self.node, timestamp=timezone.now(), metric_type="MOISTURE", value=47.5)
        self.login("farmer")
        rows = self.gql('{ latestTelemetry(nodeCode: "KAS-01") { value metricType } }')["data"]["latestTelemetry"]
        self.assertEqual(rows, [{"value": 47.5, "metricType": "MOISTURE"}])
        self.assertEqual(self.gql('{ latestTelemetry(nodeCode: "GAF-01") { value } }')["data"]["latestTelemetry"], [])
