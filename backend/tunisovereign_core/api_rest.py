"""
Django 6 REST API Layer (Django REST Framework + SimpleJWT)

Endpoints
- POST /api/auth/register/   public signup (always creates a COOP_MEMBER)
- POST /api/auth/login/      JWT pair with claims: role, governorate, wallet_address
- POST /api/auth/refresh/    refresh the access token
- /api/v1/cooperatives/ /nodes/ /telemetry/ /anomalies/ /zk-receipts/
- POST /api/v1/darja-intent/ triggers the LangGraph agent loop

RBAC (4 roles)
- COOP_MEMBER       reads/writes only inside their own governorate
- REGIONAL_AUDITOR  reads everything, incl. anomalies
- NATIONAL_ADMIN    full access
- AGENT_SERVICE     service account used by the agent / n8n
"""
from rest_framework import serializers, viewsets, permissions, status, generics
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView
from django.contrib.auth.password_validation import validate_password

from .models import (
    StakeholderUser,
    CooperativeUnit,
    ResourceNodePlot,
    TelemetryReading,
    AnomalyAndForecastEvent,
    AgentLoopExecution,
    OnChainZKReceipt,
)

Role = StakeholderUser.Role


# ============================================================================
# 1. Auth: custom JWT claims + registration
# ============================================================================
class SovereignTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user: StakeholderUser):
        token = super().get_token(user)
        token["role"] = user.role
        token["governorate"] = user.governorate
        token["wallet_address"] = user.wallet_address or ""
        token["preferred_dialect"] = user.preferred_dialect
        return token


class SovereignTokenObtainPairView(TokenObtainPairView):
    serializer_class = SovereignTokenObtainPairSerializer


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, validators=[validate_password])

    class Meta:
        model = StakeholderUser
        fields = ["id", "username", "email", "password", "governorate",
                  "wallet_address", "preferred_dialect"]
        read_only_fields = ["id"]

    def validate_wallet_address(self, value):
        if value and not (value.startswith("0x") and len(value) == 42):
            raise serializers.ValidationError("Wallet address must be a 0x-prefixed 42-char address.")
        return value

    def create(self, validated_data):
        # Security: public signup can never choose a privileged role.
        # Auditors / admins / service accounts are promoted by a NATIONAL_ADMIN.
        password = validated_data.pop("password")
        user = StakeholderUser(role=Role.COOP_MEMBER, **validated_data)
        user.set_password(password)
        user.save()
        return user


class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]


# ============================================================================
# 2. Role-based permission classes
# ============================================================================
def _role(request):
    user = request.user
    return user.role if user and user.is_authenticated else None


class IsCoopMember(permissions.BasePermission):
    """Any authenticated stakeholder (all 4 roles)."""
    def has_permission(self, request, view):
        return _role(request) in {r.value for r in Role}


class IsRegionalAuditor(permissions.BasePermission):
    def has_permission(self, request, view):
        return _role(request) in (Role.REGIONAL_AUDITOR, Role.NATIONAL_ADMIN, Role.AGENT_SERVICE)


class IsNationalAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return _role(request) == Role.NATIONAL_ADMIN


class ReadAnyWriteAdmin(permissions.BasePermission):
    """Safe methods for any stakeholder; writes only for NATIONAL_ADMIN."""
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return _role(request) is not None
        return _role(request) == Role.NATIONAL_ADMIN


class ScopedByGovernorateMixin:
    """COOP_MEMBER only sees rows of their own governorate."""
    governorate_lookup = "governorate"

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.is_authenticated and user.role == Role.COOP_MEMBER:
            return qs.filter(**{self.governorate_lookup: user.governorate})
        return qs


# ============================================================================
# 3. Serializers (explicit fields + validation)
# ============================================================================
class CooperativeUnitSerializer(serializers.ModelSerializer):
    class Meta:
        model = CooperativeUnit
        fields = ["id", "name", "governorate", "track_domain", "daily_quota_limit",
                  "contract_address", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_daily_quota_limit(self, value):
        if value < 0:
            raise serializers.ValidationError("Quota must be >= 0.")
        return value


class ResourceNodePlotSerializer(serializers.ModelSerializer):
    class Meta:
        model = ResourceNodePlot
        fields = ["id", "coop", "owner", "node_code", "crop_or_sector_type",
                  "allocated_share_pct", "is_valve_or_dispatch_active"]

    def validate_allocated_share_pct(self, value):
        if not 0 <= value <= 100:
            raise serializers.ValidationError("Share must be between 0 and 100.")
        return value


# Physical plausibility bounds per metric (validation of ingested telemetry)
METRIC_BOUNDS = {
    TelemetryReading.MetricType.SOIL_MOISTURE: (0.0, 100.0),
    TelemetryReading.MetricType.TEMPERATURE: (-20.0, 70.0),
    TelemetryReading.MetricType.AQUIFER_FLOW: (0.0, 5000.0),
    TelemetryReading.MetricType.PRESSURE_OR_STOCK: (0.0, 100000.0),
}


class TelemetryReadingSerializer(serializers.ModelSerializer):
    class Meta:
        model = TelemetryReading
        fields = ["id", "node", "timestamp", "metric_type", "value", "ingestion_protocol"]
        read_only_fields = ["id", "ingestion_protocol"]

    def validate(self, attrs):
        low, high = METRIC_BOUNDS[attrs["metric_type"]]
        if not low <= attrs["value"] <= high:
            raise serializers.ValidationError(
                {"value": f"{attrs['metric_type']} must be between {low} and {high}."}
            )
        user = self.context["request"].user
        if user.role == Role.COOP_MEMBER and attrs["node"].coop.governorate != user.governorate:
            raise serializers.ValidationError({"node": "Node is outside your governorate."})
        return attrs

    def create(self, validated_data):
        validated_data["ingestion_protocol"] = "REST"
        return super().create(validated_data)


class AnomalyAndForecastEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnomalyAndForecastEvent
        fields = ["id", "node", "detected_at", "anomaly_type", "severity",
                  "isolation_forest_score", "forecasted_deficit_24h"]
        read_only_fields = ["id", "detected_at"]


class OnChainZKReceiptSerializer(serializers.ModelSerializer):
    class Meta:
        model = OnChainZKReceipt
        fields = ["id", "agent_execution", "zk_commitment_hash", "public_inputs_json",
                  "tx_hash", "block_number", "network_name", "is_verified_on_chain"]


class AgentLoopExecutionSerializer(serializers.ModelSerializer):
    zk_receipt = OnChainZKReceiptSerializer(read_only=True)

    class Meta:
        model = AgentLoopExecution
        fields = "__all__"


class DarjaIntentSerializer(serializers.Serializer):
    thread_id = serializers.CharField(max_length=64, required=False, default="drf-darja-webhook-001")
    node_code = serializers.CharField(max_length=32, required=False, default="KAS-SBEITLA-PLOT-04")
    darja_input = serializers.CharField(max_length=2000)
    moisture_pct = serializers.FloatField(min_value=0, max_value=100, required=False, default=28.4)
    temp_c = serializers.FloatField(min_value=-20, max_value=70, required=False, default=37.2)
    flow_l_min = serializers.FloatField(min_value=0, required=False, default=182.0)


# ============================================================================
# 4. ViewSets
# ============================================================================
class CooperativeUnitViewSet(ScopedByGovernorateMixin, viewsets.ModelViewSet):
    queryset = CooperativeUnit.objects.all().order_by("-created_at")
    serializer_class = CooperativeUnitSerializer
    permission_classes = [ReadAnyWriteAdmin]
    filterset_fields = ["governorate", "track_domain"]
    search_fields = ["name"]


class ResourceNodePlotViewSet(ScopedByGovernorateMixin, viewsets.ModelViewSet):
    queryset = ResourceNodePlot.objects.select_related("coop", "owner").order_by("node_code")
    serializer_class = ResourceNodePlotSerializer
    permission_classes = [ReadAnyWriteAdmin]
    governorate_lookup = "coop__governorate"
    filterset_fields = ["coop", "crop_or_sector_type", "is_valve_or_dispatch_active"]


class TelemetryReadingViewSet(ScopedByGovernorateMixin, viewsets.ModelViewSet):
    queryset = TelemetryReading.objects.select_related("node", "node__coop").order_by("-timestamp")
    serializer_class = TelemetryReadingSerializer
    permission_classes = [IsCoopMember]
    governorate_lookup = "node__coop__governorate"
    filterset_fields = {
        "node": ["exact"],
        "node__node_code": ["exact"],
        "metric_type": ["exact"],
        "timestamp": ["gte", "lte"],
    }
    http_method_names = ["get", "post", "head", "options"]  # readings are immutable


class AnomalyAndForecastEventViewSet(viewsets.ModelViewSet):
    queryset = AnomalyAndForecastEvent.objects.select_related("node").order_by("-detected_at")
    serializer_class = AnomalyAndForecastEventSerializer
    permission_classes = [IsRegionalAuditor]
    filterset_fields = ["node", "severity", "anomaly_type"]


class OnChainZKReceiptViewSet(ScopedByGovernorateMixin, viewsets.ReadOnlyModelViewSet):
    queryset = OnChainZKReceipt.objects.select_related("agent_execution").order_by("-block_number")
    serializer_class = OnChainZKReceiptSerializer
    permission_classes = [IsCoopMember]
    # receipts carry no governorate column: coop members see receipts via public_inputs_json
    governorate_lookup = "public_inputs_json__governorate"
    filterset_fields = ["network_name", "is_verified_on_chain"]


@api_view(["POST"])
@permission_classes([IsCoopMember])
def darja_intent_webhook(request):
    """
    POST /api/v1/darja-intent/
    Runs the stateful agent loop on a Darja transcript + sensor snapshot and
    returns the execution trace. Authenticated (n8n uses an AGENT_SERVICE JWT).
    """
    ser = DarjaIntentSerializer(data=request.data)
    ser.is_valid(raise_exception=True)
    from agent.langgraph_agent import run_sovereign_agent_loop  # lazy: heavy deps

    d = ser.validated_data
    try:
        state_out = run_sovereign_agent_loop({
            **d,
            "parsed_intent": {},
            "anomaly_report": {},
            "mcp_allocation": {},
            "zk_receipt": {},
            "skills_trace": [],
            "final_explanation": "",
        })
    except Exception as exc:  # noqa: BLE001  (agent is rebuilt as a real LangGraph in Week 3)
        return Response({"detail": f"Agent loop unavailable: {type(exc).__name__}"},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response(state_out, status=status.HTTP_200_OK)
