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
