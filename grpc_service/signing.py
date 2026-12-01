"""HMAC signing contract shared by the simulator (client) and the gRPC server. No Django imports."""
import hashlib
import hmac
import os


def hmac_secret() -> str:
    return os.getenv("GRPC_HMAC_SECRET", "tunisovereign-hmac")


def sign_packet(node_code, governorate, metric_type, value, iso_timestamp, secret=None) -> str:
    payload = f"{node_code}|{governorate}|{metric_type}|{value:.2f}|{iso_timestamp}"
    return hmac.new((secret or hmac_secret()).encode(), payload.encode(), hashlib.sha256).hexdigest()
