"""
gRPC server entrypoint:  python grpc_service/server.py   (from the repo root)
Boots Django (ORM access), registers the servicer, listens on :50051.
"""
import logging
import os
import sys
import time
from concurrent import futures

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (REPO_ROOT, os.path.join(REPO_ROOT, "backend")):
    if path not in sys.path:
        sys.path.insert(0, path)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tunisovereign_config.settings")

import django  # noqa: E402
django.setup()

import grpc  # noqa: E402
from grpc_service import tunisovereign_pb2_grpc as pb2_grpc  # noqa: E402
from grpc_service.servicer import TelemetryIngestServicer  # noqa: E402


def build_server(port: int = 50051, max_workers: int = 8):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=max_workers))
    pb2_grpc.add_TelemetryIngestServiceServicer_to_server(TelemetryIngestServicer(), server)
    bound = server.add_insecure_port(f"[::]:{port}")
    return server, bound


def serve(port: int = 50051):
    server, bound = build_server(port)
    server.start()
    print(f"[TuniSovereign-AI gRPC] listening on :{bound} (proto3, HTTP/2)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.stop(0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    serve(int(os.getenv("GRPC_PORT", "50051")))
