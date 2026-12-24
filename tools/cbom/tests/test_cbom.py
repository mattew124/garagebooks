"""Tests of the generic CBOM tool, on a small invented project (no real code, no scanner: scanner results are written by hand)."""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("cbom_tool", HERE.parent / "cbom.py")
cbom = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cbom)

MARK = "py/quantum-readiness/cbom/"


def result(kind, file, line, text):
    return {"ruleId": MARK + kind, "message": {"text": text},
            "locations": [{"physicalLocation": {"artifactLocation": {"uri": file}, "region": {"startLine": line}}}]}


def sarif(*results):
    return {"runs": [{"results": list(results)}]}


CODE = "import hashlib\nimport hmac\nfrom cryptography.fernet import Fernet\n\nDIGEST = hashlib.md5(b'x')\nBOX = Fernet(b'k')\n"


@pytest.fixture
def project(tmp_path):
    """An invented project: one module, a config, an empty baseline, and declarations covering hmac."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "mod.py").write_text(CODE, encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("libone==1.0\nlibtwo[extra]==2.0  # note\n", encoding="utf-8")
    (tmp_path / "cfg").mkdir()
    config = {"name": "demo", "source": {"include": ["app/*.py"], "exclude": ["tests/*"]}, "requirements": ["requirements.txt"],
              "declared": "cfg/declared.json", "baseline": "cfg/baseline.json", "output": "cfg/cbom.cdx.json",
              "tripwire": {"modules": ["hashlib", "hmac", "cryptography"], "calls": [], "detected_covers": ["hashlib", "cryptography"],
                           "reviewed": []}}
    declared = {"assets": [{"id": "compare", "name": "Constant-time comparison", "primitive": "other",
                            "sources": [{"file": "app/mod.py", "contains": "import hmac", "covers": ["hmac"]}]}],
                "annotations": [], "dependencies": [{"name": "libone", "reason": "no crypto"}, {"name": "libtwo", "reason": "no crypto"}]}
    (tmp_path / "cfg" / "config.json").write_text(json.dumps(config), encoding="utf-8")
    (tmp_path / "cfg" / "declared.json").write_text(json.dumps(declared), encoding="utf-8")
    (tmp_path / "cfg" / "baseline.json").write_text(json.dumps({"accepted": []}), encoding="utf-8")
    return tmp_path


def write(project, name, data):
    path = project / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def load(project):
    return cbom.load_config(project / "cfg" / "config.json")


def declared_of(project):
    return json.loads((project / "cfg" / "declared.json").read_text())


def save_declared(project, declared):
    (project / "cfg" / "declared.json").write_text(json.dumps(declared), encoding="utf-8")


def build(project, *results):
    config = load(project)
    return cbom.assemble(config, declared_of(project), cbom.read_sarif(write(project, "s.sarif", sarif(*results))), [])


def named(bom):
    return {c["name"]: c for c in bom["components"]}


@pytest.mark.parametrize(("message", "expected"), [
    ("Use of algorithm SHA384", ("SHA384", None)),
    ("Use of key derivation algorithm HKDF", ("HKDF", None)),
    ("Use of algorithm SECP384R1 with key size (in bits) 384", ("SECP384R1", 384)),
    ("Block mode with unknown IV or Nonce configuration", (None, None)),
], ids=["hash", "kdf", "curve-with-size", "not-an-algorithm"])
def test_the_algorithm_is_read_from_the_scanner_message(message, expected):
    assert cbom.message_algorithm(message) == expected


@pytest.mark.parametrize(("raw", "expected"), [("SHA384", "SHA-384"), ("SHA3_256", "SHA3-256"), ("MD5", "MD5"), ("SHA1", "SHA-1")])
def test_hash_names_are_normalised(raw, expected):
    assert cbom.hash_name(raw) == expected


def test_a_cipher_with_its_mode_and_padding_on_one_line_is_one_asset(project):
    bom = build(project, result("symmetric-encryption-algorithms", "app/mod.py", 6, "Use of algorithm AES128"),
                result("block-cipher-mode", "app/mod.py", 6, "Use of algorithm CBC"),
                result("symmetric-padding-schemes", "app/mod.py", 6, "Use of algorithm PKCS7"))
    algo = named(bom)["AES-128-CBC"]["cryptoProperties"]["algorithmProperties"]
    assert (algo["primitive"], algo["parameterSetIdentifier"], algo["mode"], algo["padding"]) == ("block-cipher", "128", "cbc", "pkcs7")


def test_one_algorithm_found_in_two_places_is_one_asset_with_both_places(project):
    bom = build(project, result("hash-algorithms", "app/mod.py", 5, "Use of algorithm SHA256"),
                result("hash-algorithms", "app/other.py", 9, "Use of algorithm SHA256"))
    places = [(o["location"], o["line"]) for o in named(bom)["SHA-256"]["evidence"]["occurrences"]]
    assert places == [("app/mod.py", 5), ("app/other.py", 9)]


def test_results_outside_the_source_include_list_are_ignored(project):
    bom = build(project, result("hash-algorithms", "tests/t.py", 1, "Use of algorithm SHA1"))
    assert "SHA-1" not in named(bom)


def test_the_cbom_is_identical_on_every_run_and_has_no_timestamp(project):
    one = cbom.dump(build(project, result("hash-algorithms", "app/mod.py", 5, "Use of algorithm SHA256")))
    two = cbom.dump(build(project, result("hash-algorithms", "app/mod.py", 5, "Use of algorithm SHA256")))
    assert one == two
    assert "timestamp" not in one and json.loads(one)["specVersion"] == "1.7"


def test_the_serial_number_changes_when_the_content_does(project):
    base = build(project)["serialNumber"]
    assert build(project, result("hash-algorithms", "app/mod.py", 5, "Use of algorithm SHA256"))["serialNumber"] != base


def test_a_declaration_refines_a_detection_in_its_file_and_keeps_those_elsewhere(project):
    project.joinpath("app", "two.py").write_text("x = 1\n", encoding="utf-8")
    declared = declared_of(project)
    declared["assets"].append({"id": "box", "name": "AES-256-GCM", "primitive": "ae", "bits": 256, "mode": "gcm",
                               "sources": [{"file": "app/mod.py", "contains": "Fernet(b'k')"}],
                               "refines": [{"file": "app/mod.py", "name": "AES-GCM"}]})
    save_declared(project, declared)
    bom = build(project, result("authenticated-encryption-algorithms", "app/mod.py", 6, "Use of algorithm AES"),
                result("block-cipher-mode", "app/mod.py", 6, "Use of algorithm GCM"),
                result("authenticated-encryption-algorithms", "app/two.py", 1, "Use of algorithm AES"),
                result("block-cipher-mode", "app/two.py", 1, "Use of algorithm GCM"))
    names = [c["name"] for c in bom["components"] if c["type"] == "cryptographic-asset"]
    assert names.count("AES-256-GCM") == 1 and names.count("AES-GCM") == 1
    basis = {c["name"]: next(p["value"] for p in c["properties"] if p["name"] == "cbom:basis") for c in bom["components"]
             if c["type"] == "cryptographic-asset"}
    assert basis["AES-256-GCM"] == "declared+detected" and basis["AES-GCM"] == "detected"


def test_an_annotation_says_what_a_detected_occurrence_is_for(project):
    declared = declared_of(project)
    declared["annotations"] = [{"file": "app/mod.py", "name": "MD5", "contains": "hashlib.md5", "purpose": "cache key"}]
    save_declared(project, declared)
    bom = build(project, result("hash-algorithms", "app/mod.py", 5, "Use of algorithm MD5"))
    assert named(bom)["MD5"]["evidence"]["occurrences"][0]["additionalContext"] == "cache key"


# ---- the checks ------------------------------------------------------------------------------------------------------


def check(project, results=()):
    config = load(project)
    declared = declared_of(project)
    detected = cbom.detected_assets(cbom.read_sarif(write(project, "s.sarif", sarif(*results))), config)
    return (cbom.declared_problems(config, declared) + cbom.dependency_problems(config, declared)
            + cbom.tripwire_problems(config, declared, detected))


MD5_HIT = result("hash-algorithms", "app/mod.py", 5, "Use of algorithm MD5")
FERNET_HIT = result("symmetric-encryption-algorithms", "app/mod.py", 6, "Use of algorithm AES128")


def test_a_project_whose_crypto_is_all_accounted_for_passes(project):
    assert check(project, [MD5_HIT, FERNET_HIT]) == []


def test_the_check_fails_when_the_code_a_declaration_points_at_is_gone(project):
    (project / "app" / "mod.py").write_text(CODE.replace("import hmac\n", ""), encoding="utf-8")
    problems = check(project, [MD5_HIT, FERNET_HIT])
    assert any("compare" in p and "no longer contains" in p for p in problems)


def test_a_declaration_without_a_source_is_refused(project):
    declared = declared_of(project)
    declared["assets"].append({"id": "bare", "name": "X", "primitive": "other"})
    save_declared(project, declared)
    assert any("bare: no source reference" in p for p in check(project, [MD5_HIT, FERNET_HIT]))


def test_a_platform_declaration_may_have_no_source(project):
    declared = declared_of(project)
    declared["assets"].append({"id": "edge", "name": "Edge TLS", "assetType": "protocol", "provided_by": "platform"})
    save_declared(project, declared)
    assert check(project, [MD5_HIT, FERNET_HIT]) == []


def test_a_cryptographic_import_nothing_accounts_for_is_found(project):
    (project / "app" / "new.py").write_text("import hmac\n", encoding="utf-8")
    assert any("app/new.py uses hmac" in p for p in check(project, [MD5_HIT, FERNET_HIT]))


def test_a_detection_in_the_file_accounts_for_its_scanner_modules_but_nothing_else(project):
    (project / "app" / "new.py").write_text("import hashlib\nimport hmac\n", encoding="utf-8")
    problems = check(project, [MD5_HIT, FERNET_HIT, result("hash-algorithms", "app/new.py", 2, "Use of algorithm SHA256")])
    assert [p for p in problems if "app/new.py" in p] == ["app/new.py uses hmac, which no declaration covers, no detection "
                                                         "explains and no review excuses"]


def test_a_review_excuses_a_use_with_its_reason(project):
    config_path = project / "cfg" / "config.json"
    config = json.loads(config_path.read_text())
    (project / "app" / "new.py").write_text("import hmac\n", encoding="utf-8")
    config["tripwire"]["reviewed"] = [{"file": "app/new.py", "module": "hmac", "reason": "only for a test double"}]
    config_path.write_text(json.dumps(config), encoding="utf-8")
    assert check(project, [MD5_HIT, FERNET_HIT]) == []


def test_without_a_scanner_the_scanner_modules_are_assumed_accounted_for(project):
    config, declared = load(project), declared_of(project)
    assert cbom.tripwire_problems(config, declared, None) == []


def test_a_new_requirement_must_be_reviewed_and_a_removed_one_dropped(project):
    (project / "requirements.txt").write_text("libone==1.0\nlibthree==3.0\n", encoding="utf-8")
    problems = check(project, [MD5_HIT, FERNET_HIT])
    assert "dependency libthree is in requirements but not reviewed in the declarations" in problems
    assert "dependency libtwo is reviewed in the declarations but no longer required" in problems


def test_a_crypto_dependency_becomes_a_library_component_that_provides_its_assets(project):
    declared = declared_of(project)
    declared["dependencies"][0] = {"name": "libone", "crypto": "provides a MAC", "provides": ["compare"]}
    save_declared(project, declared)
    bom = build(project)
    library = next(c for c in bom["components"] if c["type"] == "library")
    assert library["purl"] == "pkg:pypi/libone@1.0"
    assert {"ref": "pkg:pypi/libone@1.0", "dependsOn": ["decl:compare"]} in bom["dependencies"]


# ---- the gate ----------------------------------------------------------------------------------------------------------


def gate(project, results=(), update=False):
    config = load(project)
    bom = build(project, *results)
    return cbom.gate(config, bom, cbom.read_sarif(write(project, "g.sarif", sarif())), update)


def add(project, **entry):
    declared = declared_of(project)
    declared["assets"].append({"sources": [{"file": "app/mod.py", "contains": "import hmac"}], **entry})
    save_declared(project, declared)


@pytest.mark.parametrize("entry", [
    {"id": "a", "name": "MD5", "primitive": "hash"},
    {"id": "a", "name": "SHA-1", "primitive": "hash"},
    {"id": "a", "name": "RC4", "primitive": "stream-cipher"},
    {"id": "a", "name": "3DES-CBC", "primitive": "block-cipher"},
    {"id": "a", "name": "AES-128-ECB", "primitive": "block-cipher", "bits": 128, "mode": "ecb"},
    {"id": "a", "name": "RSA", "primitive": "pke", "bits": 1024},
    {"id": "a", "name": "ECDSA-P-192", "primitive": "signature", "curve": "secp192r1"},
    {"id": "a", "name": "Old TLS", "assetType": "protocol", "protocol": "tls", "version": "1.0"},
    {"id": "a", "name": "Wire", "assetType": "protocol", "protocol": "tls", "properties": {"transport": "plaintext"}},
    {"id": "a", "name": "Client", "assetType": "protocol", "protocol": "tls", "properties": {"tls-verify": "false"}},
    {"id": "a", "name": "PRNG", "primitive": "drbg", "properties": {"rng": "insecure"}},
], ids=["md5", "sha1", "rc4", "3des", "ecb", "rsa-1024", "p192", "tls-1.0", "plaintext", "unverified", "insecure-rng"])
def test_weak_or_disallowed_cryptography_fails_the_gate(project, entry, capsys):
    add(project, **entry)
    assert gate(project) == 1
    assert "FAIL" in capsys.readouterr().out


@pytest.mark.parametrize("entry", [
    {"id": "a", "name": "SHA-384", "primitive": "hash"},
    {"id": "a", "name": "AES-256-GCM", "primitive": "ae", "bits": 256, "mode": "gcm"},
    {"id": "a", "name": "RSA", "primitive": "pke", "bits": 3072},
    {"id": "a", "name": "Ed25519", "primitive": "signature", "curve": "ed25519"},
    {"id": "a", "name": "ECDSA-P-384", "primitive": "signature", "curve": "secp384r1", "bits": 384},
    {"id": "a", "name": "Client", "assetType": "protocol", "protocol": "tls", "version": "1.3", "properties": {"min-version": "1.2"}},
], ids=["sha384", "aes-gcm", "rsa-3072", "ed25519", "p384", "tls-1.2-and-up"])
def test_sound_cryptography_passes_the_gate(project, entry):
    add(project, **entry)
    assert gate(project) == 0


def test_cbc_is_reported_but_does_not_fail(project, capsys):
    add(project, id="a", name="AES-128-CBC", primitive="block-cipher", bits=128, mode="cbc")
    assert gate(project) == 0
    assert "review-mode" in capsys.readouterr().out


def accept(project, justification):
    path = project / "cfg" / "baseline.json"
    path.write_text(json.dumps({"accepted": [{"rule": "weak-hash", "asset": "MD5", "files": ["app/mod.py"],
                                              "justification": justification}]}), encoding="utf-8")


def test_a_finding_in_the_baseline_passes_and_a_finding_not_in_it_fails(project, capsys):
    add(project, id="a", name="MD5", primitive="hash")
    accept(project, "a legacy checksum, not a security control")
    assert gate(project) == 0
    add(project, id="b", name="RC4", primitive="stream-cipher")
    assert gate(project) == 1
    assert "weak-cipher" in capsys.readouterr().out


def test_the_same_weak_algorithm_in_a_new_file_is_a_new_finding(project):
    add(project, id="a", name="MD5", primitive="hash")
    accept(project, "a legacy checksum")
    (project / "app" / "two.py").write_text("y = 2\n", encoding="utf-8")
    add(project, id="b", name="MD5", primitive="hash", sources=[{"file": "app/two.py", "contains": "y = 2"}])
    assert gate(project) == 1


def test_a_baseline_entry_without_a_reason_fails_the_gate(project, capsys):
    add(project, id="a", name="MD5", primitive="hash")
    accept(project, "TODO: say why this is acceptable")
    assert gate(project) == 1
    assert "no justification" in capsys.readouterr().out


def test_a_stale_baseline_entry_is_reported_but_does_not_fail(project, capsys):
    accept(project, "was needed once")
    assert gate(project) == 0
    assert "no longer applies" in capsys.readouterr().out


def test_updating_the_baseline_keeps_reasons_and_marks_new_findings_for_one(project):
    add(project, id="a", name="MD5", primitive="hash")
    accept(project, "a legacy checksum")
    add(project, id="b", name="RC4", primitive="stream-cipher")
    assert gate(project, update=True) == 0
    accepted = {e["asset"]: e["justification"] for e in json.loads((project / "cfg" / "baseline.json").read_text())["accepted"]}
    assert accepted["MD5"] == "a legacy checksum" and accepted["RC4"].startswith(cbom.PLACEHOLDER)
    assert gate(project) == 1       # the new one has no reason yet


def test_a_scanner_alert_outside_the_inventory_fails_the_gate_unless_accepted(project):
    config = load(project)
    alert = result("x", "app/mod.py", 5, "weak hash")
    alert["ruleId"] = "py/weak-sensitive-data-hashing"
    results = cbom.read_sarif(write(project, "a.sarif", sarif(alert)))
    assert cbom.gate(config, build(project), results) == 1


# ---- images and the command line ---------------------------------------------------------------------------------------


def test_an_image_scans_hundreds_of_ca_roots_become_one_summary():
    def cert(name, algo_ref):
        return {"bom-ref": name, "name": name, "type": "cryptographic-asset",
                "cryptoProperties": {"assetType": "certificate", "certificateProperties": {
                    "relatedCryptographicAssets": [{"ref": algo_ref, "type": "algorithm"}]}}}
    raw = {"components": [{"bom-ref": "r", "name": "RSA-PKCS1-1.5-SHA-256", "cryptoProperties": {"assetType": "algorithm"}},
                          cert("Root A", "r"), cert("Root B", "r"), cert("Root A", "r")]}
    (summary,) = cbom.fold_image_scan(raw)
    values = {p["name"]: p["value"] for p in summary["properties"]}
    assert values["cbom:roots"] == "2" and values["cbom:roots-signed-with-rsa-pkcs1-1.5-sha-256"] == "2"


def test_a_probe_becomes_library_components_with_the_value_as_the_version():
    (comp,) = cbom.probe_components({"tls-minimum": "TLSv1_2"})
    assert (comp["name"], comp["version"]) == ("tls-minimum", "TLSv1_2")


def test_the_command_line_builds_checks_and_gates(project, capsys):
    config = str(project / "cfg" / "config.json")
    path = write(project, "s.sarif", sarif(MD5_HIT, FERNET_HIT))
    assert cbom.main(["build", "--config", config, "--sarif", path]) == 0
    assert cbom.main(["check", "--config", config, "--sarif", path]) == 0
    assert (project / "cfg" / "cbom.cdx.json").read_text().endswith("}\n")
    capsys.readouterr()
    assert cbom.main(["config-get", "--config", config, "source.include"]) == 0
    assert capsys.readouterr().out.strip() == "app/*.py"


@pytest.mark.skipif(shutil.which("cyclonedx") is None, reason="cyclonedx-cli is not installed")
def test_the_output_validates_against_the_cyclonedx_schema(project):
    add(project, id="a", name="Client", assetType="protocol", protocol="tls", version="1.3")
    path = project / "out.cdx.json"
    path.write_text(cbom.dump(build(project, MD5_HIT, FERNET_HIT)), encoding="utf-8")
    run = subprocess.run(["cyclonedx", "validate", "--input-file", str(path), "--input-format", "json", "--input-version", "v1_7",
                          "--fail-on-errors"], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
