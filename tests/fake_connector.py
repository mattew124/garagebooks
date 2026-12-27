"""A stand-in claims connector (protocol v1, docs/claims-connector.md), for the tests and the dev stack.

It never talks to a provider: it answers from memory with invented values. `Fake.start()` runs it in a
thread on 127.0.0.1 for the unit tests; `python3 fake_connector.py [port]` runs it as the dev stack's
`dev-claims-connector` service, where the browser tests change its behaviour with POST /_fake/config
(the same dict as `Fake.config`) and POST /_fake/reset.
"""

import base64
import hashlib
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

TOKEN = "fake-connector-token"     # the deprecated shared token, accepted unless `token=None`
PROVIDER = "Example Salary Packaging"
ISSUER, AUDIENCE = "garagebooks", "claims-connector"
LEEWAY, MAX_LIFETIME = 30, 300


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def thumbprint(public_key):
    """The key's RFC 7638 JWK thumbprint, the `kid` of its tokens, worked out the long way (not by PyJWT): SHA-384 for
    a P-384 key, SHA-256 for an Ed25519 key (RFC 8037)."""
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        point = public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        canonical = (b'{"crv":"P-384","kty":"EC","x":"' + b64url(point[1:49]).encode()
                     + b'","y":"' + b64url(point[49:]).encode() + b'"}')
        return b64url(hashlib.sha384(canonical).digest())
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64url(hashlib.sha256(b'{"crv":"Ed25519","kty":"OKP","x":"' + b64url(raw).encode() + b'"}').digest())


def new_key(kind="p384"):
    """An ephemeral key pair, P-384 (ES384, what the ISM approves) or "ed25519" (EdDSA, still accepted while keys are
    rotated) -> (private key PEM bytes, public key PEM bytes)."""
    private = ec.generate_private_key(ec.SECP384R1()) if kind == "p384" else ed25519.Ed25519PrivateKey.generate()
    return (private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()),
            private.public_key().public_bytes(serialization.Encoding.PEM,
                                              serialization.PublicFormat.SubjectPublicKeyInfo))


def load_public_keys(folder):
    """{kid: public key} for every *.pub file in the folder."""
    keys = {}
    for path in sorted(Path(folder).glob("*.pub")):
        key = serialization.load_pem_public_key(path.read_bytes())
        keys[thumbprint(key)] = key
    return keys


# The form POST /v1/form answers with: invented fields, each with the words printed beside it.
FORM_FIELDS = (("f1", "Period from"), ("f2", "Opening reading"), ("f3", "Period to"), ("f4", "Closing reading"),
               ("f5", "Member number"))


def blank_form(fields=FORM_FIELDS, checkbox="I confirm the reading"):
    """A one-page PDF form, written by hand so this file needs nothing but the standard library when the dev stack
    runs it: a text field for each (name, printed label), one unticked tick box and a signature field."""
    escape = lambda text: text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")  # noqa: E731
    rows = [(name, label, 780 - 40 * n) for n, (name, label) in enumerate(fields)]
    tick_top = 780 - 40 * len(rows)
    text = "".join(f"BT /F1 10 Tf 50 {top - 14} Td ({escape(label)}) Tj ET\n" for _n, label, top in rows)
    text += f"BT /F1 10 Tf 74 {tick_top - 12} Td ({escape(checkbox)}) Tj ET\n"
    widgets = [f"<< /Type /Annot /Subtype /Widget /FT /Tx /T ({name}) /Rect [220 {top - 20} 420 {top}] /F 4 "
               f"/DA (/F1 10 Tf 0 g) >>" for name, _label, top in rows]
    widgets.append(f"<< /Type /Annot /Subtype /Widget /FT /Btn /T (tick) /Rect [50 {tick_top - 16} 66 {tick_top}] "
                   "/F 4 /V /Off /AS /Off /AP << /N << /Yes 6 0 R /Off 6 0 R >> >> >>")
    widgets.append(f"<< /Type /Annot /Subtype /Widget /FT /Sig /T (sign) /Rect [50 {tick_top - 80} 300 {tick_top - 40}] /F 4 >>")
    refs = " ".join(f"{7 + n} 0 R" for n in range(len(widgets)))
    objects = ["<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [" + refs + "] /DA (/F1 10 Tf 0 g) "
               "/DR << /Font << /F1 5 0 R >> >> >> >>",
               "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
               f"/Resources << /Font << /F1 5 0 R >> >> /Annots [{refs}] >>",
               f"<< /Length {len(text)} >>\nstream\n{text}endstream",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               "<< /Type /XObject /Subtype /Form /BBox [0 0 16 16] /Length 0 >>\nstream\n\nendstream",
               *widgets]
    out, offsets = bytearray(b"%PDF-1.6\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{at:010d} 00000 n \n" for at in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def defaults():
    return {
        "signed_in": True,
        # fields the preview insists on (a 422) until expense.fields has them: [{"key", "label", "type"}]
        "needs_fields": [],
        "warnings": [],
        # {"preview"|"submit"|"status": (http status, body)} replaces that answer
        "override": {},
        "code": "123456",
        "balance": 500.0,        # what GET /v1/balance says can be reimbursed
        # what GET /v1/profile answers with
        "profile": [{"key": "member_no", "label": "Member number", "value": "AB12345"},
                    {"key": "holder", "label": "Member name", "value": "Sample Person"}],
        "form_fields": [list(f) for f in FORM_FIELDS],   # what POST /v1/form's PDF holds
        "signin": {"state": "idle"},
        "statuses": {},          # provider_id -> a status entry to answer with
        "transactions": [],      # what POST /v1/transactions answers with (rows as in docs/claims-connector.md)
        "claims": [],            # ... and its claim history (one row per claim line)
        "budgets": [],           # what POST /v1/budgets answers with
        "deductions": [],        # what POST /v1/deductions answers with (the salary taken, rows as in docs/claims-connector.md)
        "session": '{"cookies": [], "origins": []}',   # what GET /v1/session answers with (PUT /v1/session replaces it)
    }


class Fake:
    def __init__(self, token=TOKEN, keys=()):
        """`token`: the deprecated shared token to accept (None: refuse it). `keys`: public keys whose signed
        tokens are accepted."""
        self.token = token
        self.keys = {thumbprint(k): k for k in keys}
        self.keys_dir = None     # if set, the keys are read from it again at each request (the dev stack rotates them)
        self.legacy_uses = 0
        self.seen_jti = {}       # jti -> exp, so a token can't be used twice
        self.config = defaults()
        self.calls = []          # (method, path, authorization header, parsed body)
        self.submitted = {}      # expense id -> provider id
        self.server = None

    def reset(self):
        self.config = defaults()
        self.calls.clear()
        self.submitted.clear()

    # ---- the protocol ---------------------------------------------------------------------------

    def handle(self, method, path, auth, body):
        self.calls.append((method, path, auth, body))
        if not self.authorised(auth):
            return 401, {"ok": False, "error": "unauthorised"}
        cfg = self.config
        if (method, path) == ("GET", "/v1/health"):
            return 200, {"ok": True, "provider": PROVIDER, "session_saved": cfg["signed_in"],
                         "signin": cfg["signin"], **{k: cfg[k] for k in ("session_valid", "session_checked_at", "session_expires") if k in cfg}}
        if (method, path) == ("GET", "/v1/profile"):
            if "profile" in cfg["override"]:
                return cfg["override"]["profile"]
            if not cfg["signed_in"]:
                return 409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}
            return 200, {"ok": True, "provider": PROVIDER, "values": cfg["profile"]}
        if (method, path) == ("POST", "/v1/form"):
            if "form" in cfg["override"]:
                return cfg["override"]["form"]
            if not str(body.get("url", "")).startswith(("https://", "http://")):
                return 400, {"ok": False, "error": "That is not an address the connector will fetch."}
            if not cfg["signed_in"]:
                return 409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}
            data = blank_form([tuple(f) for f in cfg["form_fields"]])
            return 200, {"ok": True, "name": "declaration-form.pdf", "data_base64": base64.b64encode(data).decode(),
                         "sha256": hashlib.sha256(data).hexdigest(), "fetched_at": "2026-05-20T00:00:00+00:00",
                         "cached": False}
        if (method, path) == ("GET", "/v1/balance"):
            if "balance" in cfg["override"]:
                return cfg["override"]["balance"]
            if not cfg["signed_in"] or cfg.get("session_valid") is False:
                return 409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}
            if cfg.get("lapsed"):
                return 409, {"ok": False, "error": "The session has expired.", "needs": "signin"}
            return 200, {"ok": True, "provider": PROVIDER, "available_reimbursement": cfg["balance"]}
        if (method, path) == ("GET", "/v1/session"):
            if "session" in cfg["override"]:
                return cfg["override"]["session"]
            if not cfg["signed_in"]:
                return 409, {"ok": False, "error": "No session is saved: sign in.", "needs": "signin"}
            return 200, {"ok": True, "session": cfg["session"]}
        if (method, path) == ("PUT", "/v1/session"):
            if not isinstance(body.get("session"), str):
                return 400, {"ok": False, "error": "session must be a string."}
            cfg["signed_in"], cfg["session"] = True, body["session"]
            return 200, {"ok": True}
        if (method, path) == ("POST", "/v1/signin"):
            cfg["signin"] = {"state": "code_needed", "message": "Enter the code the provider sent you.",
                             "since": cfg.get("since", "2026-12-04T01:00:00+00:00")}
            return 200, {"ok": True, "state": "starting"}
        if (method, path) == ("POST", "/v1/signin/code"):
            if body.get("code") == cfg["code"]:
                cfg["signed_in"], cfg["signin"] = True, {"state": "signed_in"}
                cfg.pop("lapsed", None)
                if "session_valid" in cfg:
                    cfg["session_valid"] = True
            else:
                cfg["signin"] = {"state": "failed", "error": "That code was not accepted."}
            return 200, {"ok": True, "state": "checking"}
        if (method, path) == ("POST", "/v1/status"):
            if "status" in cfg["override"]:
                return cfg["override"]["status"]
            claims = [cfg["statuses"].get(i) or {"provider_id": i, "status": None, "error": "not found"}
                      for i in body.get("provider_ids", [])]
            return 200, {"ok": True, "claims": claims}
        if (method, path) == ("POST", "/v1/transactions"):
            if "transactions" in cfg["override"]:
                return cfg["override"]["transactions"]
            if not cfg["signed_in"] or cfg.get("lapsed"):
                return 409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}
            since, until = body.get("since") or "0000-00-00", body.get("to") or "9999-99-99"
            keep = [t for t in cfg["transactions"] if not isinstance(t, dict) or since <= str(t.get("date")) <= until]
            return 200, {"ok": True, "provider": PROVIDER, "transactions": keep, "claims": [c for c in cfg["claims"] if not isinstance(c, dict) or str(c.get("date")) >= since]}
        if (method, path) == ("POST", "/v1/budgets"):
            if "budgets" in cfg["override"]:
                return cfg["override"]["budgets"]
            return 200, {"ok": True, "provider": PROVIDER, "budgets": cfg["budgets"]}
        if (method, path) == ("POST", "/v1/deductions"):
            if "deductions" in cfg["override"]:
                return cfg["override"]["deductions"]
            if not cfg["signed_in"]:
                return 409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}
            since, until = body.get("since") or "0000-00-00", body.get("to") or "9999-99-99"
            keep = [d for d in cfg["deductions"] if not isinstance(d, dict) or since <= str(d.get("date")) <= until]
            return 200, {"ok": True, "provider": PROVIDER, "deductions": keep, "daily": []}
        if method == "POST" and path in ("/v1/renewal/preview", "/v1/renewal/submit"):
            return self.renewal(path.rsplit("/", 1)[1], body)
        if method == "POST" and path in ("/v1/preview", "/v1/submit"):
            return self.claim(path.rsplit("/", 1)[1], body)
        return 404, {"ok": False, "error": "no such call"}

    def authorised(self, auth):
        """The connector side of the contract in docs/claims-connector.md: a signed token (ES384 or EdDSA to match the key, a known kid,
        the right issuer and audience, short-lived, used once) or, while allowed, the shared token."""
        if not auth or not auth.startswith("Bearer "):
            return False
        bearer = auth[len("Bearer "):]
        if self.keys_dir:
            self.keys = load_public_keys(self.keys_dir)
        if self.token is not None and bearer == self.token:
            self.legacy_uses += 1
            return True
        try:
            header = jwt.get_unverified_header(bearer)
            key = self.keys.get(header.get("kid"))
            alg = "ES384" if isinstance(key, ec.EllipticCurvePublicKey) else "EdDSA"
            if key is None or header.get("alg") != alg:
                return False
            claims = jwt.decode(bearer, key, algorithms=[alg], audience=AUDIENCE, issuer=ISSUER,
                                leeway=LEEWAY, options={"require": ["exp", "iat", "jti", "iss", "aud"]})
        except jwt.PyJWTError:
            return False
        if claims["exp"] - claims["iat"] > MAX_LIFETIME or claims["iat"] > time.time() + LEEWAY:
            return False
        now = time.time()
        self.seen_jti = {j: e for j, e in self.seen_jti.items() if e + LEEWAY > now}
        if claims["jti"] in self.seen_jti:
            return False
        self.seen_jti[claims["jti"]] = claims["exp"]
        return True

    def claim(self, kind, body):
        cfg = self.config
        if kind in cfg["override"]:
            return cfg["override"][kind]
        if not cfg["signed_in"]:
            return 409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}
        exp = body.get("expense") or {}
        fields = exp.get("fields") or {}
        missing = [f for f in cfg["needs_fields"] if not fields.get(f["key"])]
        if missing:
            return 422, {"ok": False, "error": "The form needs more details.", "needs_fields": missing}
        amount = round(float(exp.get("amount", 0)), 2)
        gst = round(float(fields["gst"]), 2) if fields.get("gst") else round(amount / 11, 2)
        warnings = list(cfg["warnings"])
        if exp.get("id") in self.submitted:
            warnings.append("Already claimed: reference " + self.submitted[exp["id"]])
        if kind == "preview":
            return 200, {"ok": True, "provider": PROVIDER, "kind": "running cost", "car": exp.get("car", {}).get("name", ""),
                         "amount": amount, "gst": gst, "ex_gst": round(amount - gst, 2), "fields": fields,
                         "summary": [f"Claim ${amount:.2f} for {exp.get('category')}", f"Dated {exp.get('date')}"],
                         "warnings": warnings}
        if body.get("confirm") is not True:
            return 400, {"ok": False, "error": "confirm must be true"}
        if warnings:
            return 400, {"ok": False, "error": warnings[0]}
        n = len(self.submitted) + 1
        self.submitted[exp["id"]] = f"REF{n:04d}"
        return 200, {"ok": True, "provider_id": f"P{n:04d}", "reference": f"REF{n:04d}", "status": "Submitted",
                     "amount": amount}

    def renewal(self, kind, body):
        cfg = self.config
        if f"renewal_{kind}" in cfg["override"]:
            return cfg["override"][f"renewal_{kind}"]
        if not cfg["signed_in"]:
            return 409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}
        exp = body.get("expense") or {}
        missing = [f for f in cfg["needs_fields"] if not (exp.get("fields") or {}).get(f["key"])]
        if missing:
            return 422, {"ok": False, "error": "The form needs more details.", "needs_fields": missing}
        warnings = list(cfg["warnings"])
        if exp.get("id") in self.submitted:
            warnings.append("A renewal is already in progress for this car.")
        if kind == "preview":
            return 200, {"ok": True, "provider": PROVIDER, "kind": "registration renewal",
                         "car": exp.get("car", {}).get("name", ""), "summary": ["Renewal request for the registration"],
                         "warnings": warnings, "declaration": "Example declaration:\n- The details are correct."}
        if body.get("confirm") is not True or body.get("accept_declaration") is not True:
            return 400, {"ok": False, "error": "confirm and accept_declaration must be true"}
        if warnings:
            return 400, {"ok": False, "error": warnings[0]}
        self.submitted[exp["id"]] = f"RENEWAL{len(self.submitted) + 1:04d}"
        return 200, {"ok": True, "provider_id": self.submitted[exp["id"]], "reference": None,
                     "status": "Renewal requested"}

    def invoice_bytes(self, body):
        """The invoice the last request carried, decoded (None if it carried none)."""
        invoice = (body or {}).get("invoice")
        return base64.b64decode(invoice["data_base64"]) if invoice else None

    # ---- serving it -----------------------------------------------------------------------------

    def handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if status == 401:
                    self.send_header("WWW-Authenticate", 'Bearer error="invalid_token"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n) or b"{}") if n else {}

            def do_GET(self):   # noqa: N802 - http.server's names
                self.reply(*fake.handle("GET", self.path, self.headers.get("Authorization"), {}))

            def do_PUT(self):   # noqa: N802
                self.reply(*fake.handle("PUT", self.path, self.headers.get("Authorization"), self.body()))

            def do_POST(self):  # noqa: N802
                body = self.body()
                if self.path == "/_fake/config":
                    for key, value in body.items():
                        fake.config[key] = {k: tuple(v) for k, v in value.items()} if key == "override" else value
                    return self.reply(200, {"ok": True})
                if self.path == "/_fake/reset":
                    fake.reset()
                    return self.reply(200, {"ok": True})
                self.reply(*fake.handle("POST", self.path, self.headers.get("Authorization"), body))
                return None

            def log_message(self, *args):
                pass

        return Handler

    def start(self, host="127.0.0.1", port=0):
        self.server = ThreadingHTTPServer((host, port), self.handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://{host}:{self.server.server_address[1]}"

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


if __name__ == "__main__":
    # FAKE_CONNECTOR_KEYS_DIR: the folder of public keys (*.pub) whose signed tokens it accepts. With it set
    # the shared token is refused.
    keys_dir = os.environ.get("FAKE_CONNECTOR_KEYS_DIR")
    fake = Fake(token=None) if keys_dir else Fake()
    fake.keys_dir = keys_dir
    host = "0.0.0.0"  # nosec B104 - the dev stack's own network only, never published
    server = ThreadingHTTPServer((host, int(sys.argv[1]) if len(sys.argv) > 1 else 8765), fake.handler())
    server.serve_forever()
