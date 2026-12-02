"""
Strawberry GraphQL gateway  ->  /graphql/

One round-trip returns:
  Cooperative -> Resource nodes -> latest 10 anomalies -> agent executions -> ZK receipt
N+1 prevention: every relation is resolved through a request-scoped DataLoader, so the whole
tree costs a constant number of SQL queries (1 per level), whatever the number of nodes.

Security: JWT (same tokens as REST). COOP_MEMBER is scoped to their governorate and cannot
see anomalies / agent traces (same rule as the REST API); auditors, admins and the agent can.
"""
import datetime
from dataclasses import dataclass, field
from typing import Any, List, Optional

import strawberry
from asgiref.sync import sync_to_async
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from strawberry.dataloader import DataLoader
from strawberry.permission import BasePermission, PermissionExtension
from strawberry.scalars import JSON
from strawberry.types import Info

from .models import (
    AgentLoopExecution, AnomalyAndForecastEvent, CooperativeUnit,
    OnChainZKReceipt, ResourceNodePlot, StakeholderUser, TelemetryReading,
)

Role = StakeholderUser.Role
AUDIT_ROLES = (Role.REGIONAL_AUDITOR, Role.NATIONAL_ADMIN, Role.AGENT_SERVICE)
ANOMALIES_PER_NODE = 10


# ----------------------------------------------------------------------------
# Request context + DataLoaders
# ----------------------------------------------------------------------------
def _group(rows, key):
    out = {}
    for row in rows:
        out.setdefault(key(row), []).append(row)
    return out


@sync_to_async
def _nodes_by_coop(coop_ids):
    rows = ResourceNodePlot.objects.filter(coop_id__in=coop_ids).order_by("node_code")
    return _group(rows, lambda r: str(r.coop_id))


@sync_to_async
def _anomalies_by_node(node_ids):
    rows = (AnomalyAndForecastEvent.objects.filter(node_id__in=node_ids)
            .annotate(rn=Window(RowNumber(), partition_by=[F("node_id")], order_by=F("detected_at").desc()))
            .filter(rn__lte=ANOMALIES_PER_NODE).order_by("node_id", "-detected_at"))
    return _group(rows, lambda r: r.node_id)


@sync_to_async
def _executions_by_node(node_ids):
    rows = (AgentLoopExecution.objects.filter(node_id__in=node_ids).order_by("-created_at"))
    return _group(rows, lambda r: r.node_id)


@sync_to_async
def _receipts_by_execution(exec_ids):
    rows = OnChainZKReceipt.objects.filter(agent_execution_id__in=exec_ids)
    return {r.agent_execution_id: r for r in rows}


def _make_loader(fetch, many=True):
    async def batch(keys):
        grouped = await fetch(list(keys))
        return [grouped.get(k, [] if many else None) for k in keys]
    return DataLoader(load_fn=batch)


@dataclass
class GQLContext:
    request: Any
    user: Any = None
    loaders: dict = field(default_factory=dict)

    def __post_init__(self):
        self.loaders = {
            "nodes": _make_loader(_nodes_by_coop),
            "anomalies": _make_loader(_anomalies_by_node),
            "executions": _make_loader(_executions_by_node),
            "receipt": _make_loader(_receipts_by_execution, many=False),
        }

    @property
    def role(self):
        return getattr(self.user, "role", None)


# ----------------------------------------------------------------------------
# Permissions
# ----------------------------------------------------------------------------
class IsAuthenticated(BasePermission):
    message = "Authentication credentials were not provided (send a Bearer JWT)."

    def has_permission(self, source, info: Info, **kwargs) -> bool:
        return info.context.user is not None


class IsAuditor(BasePermission):
    message = "Auditor, admin or agent role required."

    def has_permission(self, source, info: Info, **kwargs) -> bool:
        return info.context.role in AUDIT_ROLES


auth_required = PermissionExtension(permissions=[IsAuthenticated()])
# Coop members just get an empty list here (no error) - same visibility as the REST API.
auditors_only = PermissionExtension(permissions=[IsAuditor()], fail_silently=True)


# ----------------------------------------------------------------------------
# Types
# ----------------------------------------------------------------------------
@strawberry.type
class ZKReceiptType:
    id: int
    zk_commitment_hash: str
    tx_hash: str
    block_number: int
    network_name: str
    is_verified_on_chain: bool
    public_inputs: JSON

    @staticmethod
    def from_model(r):
        return ZKReceiptType(
            id=r.id, zk_commitment_hash=r.zk_commitment_hash, tx_hash=r.tx_hash,
            block_number=r.block_number, network_name=r.network_name,
            is_verified_on_chain=r.is_verified_on_chain, public_inputs=r.public_inputs_json)


@strawberry.type
class AgentExecutionType:
    id: int
    thread_id: str
    trigger_source: str
    darja_transcript: str
    final_recommendation: str
    confidence_score: float
    created_at: datetime.datetime
    mcp_tools_invoked: JSON
    skills_executed: JSON

    @strawberry.field
    async def zk_receipt(self, info: Info) -> Optional[ZKReceiptType]:
        r = await info.context.loaders["receipt"].load(self.id)
        return ZKReceiptType.from_model(r) if r else None

    @staticmethod
    def from_model(e):
        return AgentExecutionType(
            id=e.id, thread_id=e.thread_id, trigger_source=e.trigger_source,
            darja_transcript=e.darja_transcript, final_recommendation=e.final_recommendation,
            confidence_score=e.confidence_score, created_at=e.created_at,
            mcp_tools_invoked=e.mcp_tools_invoked, skills_executed=e.skills_executed)


@strawberry.type
class AnomalyType:
    id: int
    anomaly_type: str
    severity: str
    isolation_forest_score: float
    forecasted_deficit_24h: float
    detected_at: datetime.datetime

    @staticmethod
    def from_model(a):
        return AnomalyType(
            id=a.id, anomaly_type=a.anomaly_type, severity=a.severity,
            isolation_forest_score=a.isolation_forest_score,
            forecasted_deficit_24h=a.forecasted_deficit_24h, detected_at=a.detected_at)


@strawberry.type
class TelemetryType:
    node_code: str
    metric_type: str
    value: float
    timestamp: datetime.datetime
    ingestion_protocol: str


@strawberry.type
class ResourceNodeType:
    id: int
    node_code: str
    crop_or_sector_type: str
    allocated_share_pct: float
    is_valve_or_dispatch_active: bool

    @strawberry.field(extensions=[auditors_only])
    async def latest_anomalies(self, info: Info, limit: int = ANOMALIES_PER_NODE) -> List[AnomalyType]:
        rows = await info.context.loaders["anomalies"].load(self.id)
        return [AnomalyType.from_model(a) for a in rows[: max(0, min(limit, ANOMALIES_PER_NODE))]]

    @strawberry.field(extensions=[auditors_only])
    async def agent_executions(self, info: Info) -> List[AgentExecutionType]:
        rows = await info.context.loaders["executions"].load(self.id)
        return [AgentExecutionType.from_model(e) for e in rows]

    @staticmethod
    def from_model(n):
        return ResourceNodeType(
            id=n.id, node_code=n.node_code, crop_or_sector_type=n.crop_or_sector_type,
            allocated_share_pct=n.allocated_share_pct,
            is_valve_or_dispatch_active=n.is_valve_or_dispatch_active)


@strawberry.type
class CooperativeType:
    id: strawberry.ID
    name: str
    governorate: str
    track_domain: str
    daily_quota_limit: float
    contract_address: str

    @strawberry.field
    async def nodes(self, info: Info) -> List[ResourceNodeType]:
        rows = await info.context.loaders["nodes"].load(self.id)
        return [ResourceNodeType.from_model(n) for n in rows]

    @staticmethod
    def from_model(c):
        return CooperativeType(
            id=strawberry.ID(str(c.id)), name=c.name, governorate=c.governorate,
            track_domain=c.track_domain, daily_quota_limit=c.daily_quota_limit,
            contract_address=c.contract_address)


# ----------------------------------------------------------------------------
# Query
# ----------------------------------------------------------------------------
def _scoped(qs, ctx, lookup):
    if ctx.role == Role.COOP_MEMBER:
        return qs.filter(**{lookup: ctx.user.governorate})
    return qs


@strawberry.type
class Query:
    @strawberry.field(extensions=[auth_required])
    async def cooperatives(self, info: Info, governorate: Optional[str] = None) -> List[CooperativeType]:
        ctx = info.context

        @sync_to_async
        def fetch():
            qs = _scoped(CooperativeUnit.objects.order_by("name"), ctx, "governorate")
            if governorate:
                qs = qs.filter(governorate=governorate)
            return list(qs)

        return [CooperativeType.from_model(c) for c in await fetch()]

    @strawberry.field(extensions=[auth_required])
    async def zk_receipts(self, info: Info, verified_only: bool = False, limit: int = 50) -> List[ZKReceiptType]:
        ctx = info.context

        @sync_to_async
        def fetch():
            qs = OnChainZKReceipt.objects.order_by("-block_number")
            if ctx.role == Role.COOP_MEMBER:
                qs = qs.filter(agent_execution__node__coop__governorate=ctx.user.governorate)
            if verified_only:
                qs = qs.filter(is_verified_on_chain=True)
            return list(qs[: max(1, min(limit, 200))])

        return [ZKReceiptType.from_model(r) for r in await fetch()]

    @strawberry.field(extensions=[auth_required])
    async def latest_telemetry(self, info: Info, node_code: str, metric_type: Optional[str] = None,
                               limit: int = 50) -> List[TelemetryType]:
        ctx = info.context

        @sync_to_async
        def fetch():
            qs = TelemetryReading.objects.filter(node__node_code=node_code).select_related("node")
            qs = _scoped(qs, ctx, "node__coop__governorate")
            if metric_type:
                qs = qs.filter(metric_type=metric_type)
            return list(qs.order_by("-timestamp")[: max(1, min(limit, 500))])

        return [TelemetryType(node_code=r.node.node_code, metric_type=r.metric_type, value=r.value,
                              timestamp=r.timestamp, ingestion_protocol=r.ingestion_protocol)
                for r in await fetch()]


schema = strawberry.Schema(query=Query)
