"""A PDF form (AcroForm): list its fields, fill them, and sign the result. Nothing here knows what the form is for,
and nothing touches the database or the network.

pikepdf reads and fills; pyHanko signs, incrementally, after the fields are filled and the signature field has been
made read-only (changing either afterwards would break the signature).
"""

import io
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pikepdf
from asn1crypto import keys as asn1_keys
from asn1crypto import x509 as asn1_x509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
from pyhanko.sign import signers
from pyhanko.stamp import TextStampStyle
from pyhanko_certvalidator.registry import SimpleCertificateStore

TEXT, CHOICE, BUTTON, SIGNATURE = "text", "choice", "button", "signature"
KINDS = {"/Tx": TEXT, "/Ch": CHOICE, "/Btn": BUTTON, "/Sig": SIGNATURE}
MAX_TEMPLATE_BYTES = 2 * 1024 * 1024       # it goes out again as an email attachment (Graph takes about 3 MB)
MAX_FIELDS = 300
MAX_DEPTH = 10
READ_ONLY = 1                              # the field flag (/Ff, bit 1)
PUSH_BUTTON = 1 << 16                      # a button that does something, and holds no choice
CERTIFICATE_DAYS = 3650


class FormError(ValueError):
    """The PDF can't be used as a form; the message is fit to show."""


@dataclass(frozen=True)
class Field:
    name: str          # fully qualified: parent.child
    kind: str          # TEXT, CHOICE, BUTTON or SIGNATURE
    value: str         # what the template holds now ("" for nothing)
    options: tuple = ()   # a tick box's or option group's "on" states


def _open(data):
    try:
        return pikepdf.open(io.BytesIO(data))
    except pikepdf.PasswordError:
        raise FormError("That PDF needs a password to open. Save a copy without one.") from None
    except pikepdf.PdfError:
        raise FormError("That file isn't a PDF that can be read.") from None


def _value(obj):
    if obj is None:
        return ""
    if isinstance(obj, pikepdf.Name):
        return str(obj)[1:]
    return str(obj) if isinstance(obj, pikepdf.String) else ""


def _terminals(pdf):
    """-> (name, kind, value, field object, widget annotations) for each field that holds a value."""
    form = pdf.Root.get("/AcroForm")
    if form is None:
        return

    def walk(obj, prefix, kind, value, depth):
        name = prefix
        if "/T" in obj:
            name = f"{prefix}.{obj.T}" if prefix else str(obj.T)
        kind = str(obj.FT) if "/FT" in obj else kind
        value = obj.V if "/V" in obj else value
        kids = list(obj.get("/Kids", []))
        named = [k for k in kids if "/T" in k]
        if named and depth < MAX_DEPTH:
            for kid in named:
                yield from walk(kid, name, kind, value, depth + 1)
        elif name and kind in KINDS:
            yield name, KINDS[kind], value, obj, kids or [obj]

    for top in form.get("/Fields", []):
        yield from walk(top, "", None, None, 0)


def on_states(widget):
    """The states that show a button widget as chosen (the names of its drawings, but for Off)."""
    drawings = widget.get("/AP")
    normal = None if drawings is None else drawings.get("/N")
    if not isinstance(normal, pikepdf.Dictionary):
        return ()
    return tuple(str(key)[1:] for key, _drawing in normal.items() if str(key) != "/Off")


def fields(data):
    """The form's fields, in the form's own order, one for each name. Raises FormError."""
    with _open(data) as pdf:
        found = {}
        for name, kind, value, obj, widgets in _terminals(pdf):
            if kind == SIGNATURE and value is not None:
                raise FormError("That PDF is already signed. Use a blank copy of the form.")
            options = ()
            if kind == BUTTON and not int(obj.get("/Ff", 0)) & PUSH_BUTTON:
                options = tuple(dict.fromkeys(s for w in widgets for s in on_states(w)))
            found.setdefault(name, Field(name, kind, "" if kind == SIGNATURE else _value(value), options))
    if not found:
        raise FormError("That PDF has no form fields to fill in.")
    if len(found) > MAX_FIELDS:
        raise FormError(f"That form has more than {MAX_FIELDS} fields.")
    return list(found.values())


def fill(template, values, signature_field=None, states=None):
    """`template` with each text or choice field named in `values` set to its text, each tick box or option group named
    in `states` set to that state ("Off" for none), everything else as it was, and
    `signature_field` read-only. Viewers are asked to draw the values (NeedAppearances), and the filled fields get
    their own drawing too, for the viewers that don't."""
    with _open(template) as pdf:
        form = pdf.Root.get("/AcroForm")
        if form is None:
            raise FormError("That PDF has no form fields to fill in.")
        if "/XFA" in form:             # a second, XML form that would be shown instead of the fields
            del form["/XFA"]
        untouched = []                 # (widget, the drawing it had)
        for name, kind, _, obj, widgets in _terminals(pdf):
            if name in values and kind in (TEXT, CHOICE):
                obj.V = pikepdf.String(values[name])
                for key in ("/RV", "/I"):
                    if key in obj:
                        del obj[key]
                for widget in widgets:
                    if "/AP" in widget:
                        del widget["/AP"]
                continue
            if states and name in states and kind == BUTTON:
                state = states[name]
                if state != "Off" and not any(state in on_states(w) for w in widgets):
                    raise FormError(f"The form field {name} has no option {state}.")
                obj.V = pikepdf.Name("/" + state)
                for widget in widgets:
                    widget["/AS"] = pikepdf.Name("/" + (state if state in on_states(widget) else "Off"))
            if name == signature_field and kind == SIGNATURE:
                obj["/Ff"] = int(obj.get("/Ff", 0)) | READ_ONLY
            untouched += [(widget, widget.get("/AP")) for widget in widgets]
        form["/NeedAppearances"] = True
        pdf.generate_appearance_streams()
        for widget, drawing in untouched:
            if drawing is not None:
                widget["/AP"] = drawing
        form["/NeedAppearances"] = True
        out = io.BytesIO()
        pdf.save(out)
    return out.getvalue()


def new_certificate(name, now=None):
    """A self-signed P-384 certificate for signing documents as `name` -> (certificate PEM, private key PEM)."""
    now = now or datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP384R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    usage = x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                          data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                          encipher_only=False, decipher_only=False)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=CERTIFICATE_DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(usage, critical=True).sign(key, hashes.SHA384()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


def certificate_name(cert_pem):
    cert = x509.load_pem_x509_certificate(cert_pem.encode())
    return cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value


def sign(pdf, cert_pem, key_pem, field, stamp):
    """`pdf` with a signature added as an incremental update (SHA-384): in the form's signature field `field`, showing
    `stamp`, or an invisible one when `field` is None."""
    cert = x509.load_pem_x509_certificate(cert_pem.encode()).public_bytes(serialization.Encoding.DER)
    key = serialization.load_pem_private_key(key_pem.encode(), password=None).private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    signer = signers.SimpleSigner(signing_cert=asn1_x509.Certificate.load(cert),
                                  signing_key=asn1_keys.PrivateKeyInfo.load(key),
                                  cert_registry=SimpleCertificateStore())
    meta = signers.PdfSignatureMetadata(field_name=field or "Signature", md_algorithm="sha384")
    # pyHanko fills %(...)s into the stamp's text, so a % in the owner's words is doubled.
    style = TextStampStyle(stamp_text=stamp.replace("%", "%%"), border_width=0)
    out = io.BytesIO()
    signers.PdfSigner(meta, signer, stamp_style=style).sign_pdf(
        IncrementalPdfFileWriter(io.BytesIO(pdf), strict=False), output=out)
    return out.getvalue()
