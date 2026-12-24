"""Run inside the built image (no network): the cryptographic facts only the image knows. Prints one JSON object."""
import json
import ssl

out = {"python-ssl-openssl": ssl.OPENSSL_VERSION.split()[1]}
context = ssl.create_default_context()
out["default-tls-minimum"] = context.minimum_version.name
out["default-tls-maximum"] = context.maximum_version.name
out["default-verify-mode"] = context.verify_mode.name
out["default-check-hostname"] = str(context.check_hostname).lower()
try:
    from cryptography.hazmat.backends.openssl import backend
    out["cryptography-openssl"] = backend.openssl_version_text().split()[1]
except Exception as exc:  # noqa: BLE001 - a missing fact is reported as missing, never a failed probe
    out["cryptography-openssl"] = f"unavailable ({type(exc).__name__})"
try:
    import psycopg
    out["libpq"] = str(psycopg.pq.version())
except Exception as exc:  # noqa: BLE001 - same
    out["libpq"] = f"unavailable ({type(exc).__name__})"
print(json.dumps(out, sort_keys=True))
