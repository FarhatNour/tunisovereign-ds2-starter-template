# TuniSovereign-AI — DS2 Capstone (Track 1: TunicChain-Sovereign)

ISG Tunis · AI Engineering & Software Architecture in Django · Academic year 2026–2027
Autonomous ZK water & agricultural co-op network for Tunisia's interior governorates
(Kasserine, Sidi Bouzid, Gafsa, Kairouan, Tozeur).

**Stack:** Django 6 · DRF + SimpleJWT · Strawberry GraphQL · gRPC (proto3) · scikit-learn · LangGraph · FastMCP ·
Solidity + Web3.py (Foundry Anvil) · Streamlit · n8n · Docker Compose.

## Run everything (one command)

```bash
docker compose up --build
```

| Service | URL / port | What it is |
|---|---|---|
| Django admin | http://localhost:8000/admin/ | create a superuser: `docker compose exec backend python manage.py createsuperuser` |
| REST API | http://localhost:8000/api/v1/ | JWT-protected (see below) |
| GraphQL | http://localhost:8000/graphql/ | GraphiQL IDE in debug mode |
| gRPC | localhost:50051 | `StreamTelemetry`, `TriggerUrgentAudit` |
| Dashboard | http://localhost:8501 | Streamlit command center (starter, Week 4) |
| n8n | http://localhost:5678 | boundary workflows |
| Anvil | http://localhost:8545 | local EVM chain |

On startup the `backend` service migrates the DB and runs `seed_demo` (4 demo users, 5 co-ops, 5 nodes;
password `Demo-Passw0rd-2026!`), then the `simulator` service streams a signed 24 h scenario
(with one injected anomaly in Kasserine) into the gRPC server.

### Without Docker (local)

```bash
python -m venv .venv && .venv\Scripts\activate          # Python 3.12+
pip install -r requirements.txt
cp .env.example .env                                     # copy .env.example .env on Windows
docker compose up -d db                                  # or: set USE_SQLITE=1 to skip Postgres
cd backend && python manage.py migrate && python manage.py seed_demo
python manage.py runserver                               # terminal 1
python ../grpc_service/server.py                         # terminal 2 (from repo root)
python simulator/tunisian_simulator.py --target localhost:50051   # terminal 3 (from repo root)
```

Tests (26): `cd backend && set USE_SQLITE=1 && python manage.py test tunisovereign_core`

## Architecture

```
Simulator --gRPC (HMAC-signed, HTTP/2)--> gRPC Servicer --> PostgreSQL <-- REST (DRF+JWT) / GraphQL (DataLoader) <-- Dashboard
                                              |
                              ML anomaly (IsolationForest)  -->  LangGraph agent  <-->  FastMCP + 3 Skills
                                                                        |
                                                          Web3.py --> TuniSovereignLedger.sol (Anvil / L2)
                                                                        |
                                                              n8n boundary workflows (alerts / open data)
```

UML (in `docs/uml/`): `class_diagram.png` is **generated from the Django models**
(`cd backend && python ../docs/uml/generate_class_diagram.py`), plus
`sequence_auth_rest.png` and `sequence_grpc_pipeline.png` (PlantUML sources included).

## API quick reference

| Protocol | Endpoint | Notes |
|---|---|---|
| REST | `POST /api/auth/register/` | public; always creates a `COOP_MEMBER` |
| REST | `POST /api/auth/login/` · `/api/auth/refresh/` | JWT with claims `role`, `governorate`, `wallet_address` |
| REST | `/api/v1/cooperatives/ nodes/ telemetry/ anomalies/ zk-receipts/` | filtering, ordering, pagination, role scoping |
| REST | `POST /api/v1/darja-intent/` | triggers the agent loop (returns 503 until the real LangGraph loop lands) |
| GraphQL | `POST /graphql/` | cooperatives → nodes → latest 10 anomalies → agent executions → ZK receipt; `zkReceipts`, `latestTelemetry` |
| gRPC | `TelemetryIngestService.StreamTelemetry` | client-streaming; rejects bad HMAC / unknown node / out-of-range values |

**Roles:** `COOP_MEMBER` (own governorate only) · `REGIONAL_AUDITOR` · `NATIONAL_ADMIN` · `AGENT_SERVICE`.
Anomalies and agent traces are visible to auditors, admins and the agent, not to co-op members.

Example:
```bash
curl -X POST localhost:8000/api/auth/login/ -H "Content-Type: application/json" \
     -d '{"username":"demo_auditor","password":"Demo-Passw0rd-2026!"}'
curl localhost:8000/api/v1/cooperatives/ -H "Authorization: Bearer <access>"
```

## Project status

| Week | Scope | Status |
|---|---|---|
| 1 | Models, UML, 4-role JWT, REST, GraphQL (DataLoader), gRPC, simulator, Docker | ✅ done |
| 2 | IsolationForest + rolling z-score with Precision/Recall/F1, FastMCP server, 3 unit-tested skills | ⏳ |
| 3 | Real cyclic LangGraph agent with PostgreSQL checkpointing, Solidity contract + Web3.py + ZK commitment | ⏳ |
| 4 | Streamlit dashboard (map, charts, trace, receipt verifier), SSE/WebSockets, n8n workflows, demo video | ⏳ |

Known gap: `agent/langgraph_agent.py` is still the starter's plain function (it is replaced by a real LangGraph in Week 3).
Ingestion and the API keep working when the agent fails.

## Repository layout

```
backend/            Django project (tunisovereign_config) + app tunisovereign_core
                    models.py · api_rest.py · schema_graphql.py · graphql_view.py · tests.py · management/commands/seed_demo.py
grpc_service/       server.py · servicer.py · signing.py · generated *_pb2*.py
protos/             tunisovereign.proto (regenerate stubs: see below)
simulator/          tunisian_simulator.py (diurnal data, labelled anomalies, gRPC client)
agent/ mcp_server/ contracts/ dashboard/ workflows/   Weeks 2-4
docs/uml/           class + sequence diagrams
```

Regenerate gRPC stubs after editing the proto:
```bash
python -m grpc_tools.protoc -I protos --python_out=grpc_service --grpc_python_out=grpc_service protos/tunisovereign.proto
# then change "import tunisovereign_pb2" to "from . import tunisovereign_pb2" in grpc_service/tunisovereign_pb2_grpc.py
```

## Secrets
Never commit `.env`. `.env.example` only holds local development defaults (Anvil's public test key, a demo HMAC secret).
