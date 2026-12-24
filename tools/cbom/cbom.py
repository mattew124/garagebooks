#!/usr/bin/env python3
"""Cryptographic bill of materials (CBOM, CycloneDX 1.7) for a source tree, and a gate on it.

Nothing in this file is specific to one project: a project supplies a config file, a file of reviewed
declarations and a baseline of accepted findings (see README.md). Standard library only.

    cbom.py build    --config C --sarif S [--image-scan F] [--image-probe F] [--output O]
    cbom.py check    --config C [--sarif S]      declarations still match the code; nothing undeclared
    cbom.py gate     --config C --sarif S [--update-baseline]
    cbom.py validate --file F                    schema check with cyclonedx-cli
    cbom.py image-fold --scan RAW --out FILE     reduce a CBOMkit-theia scan of an image
    cbom.py config-get --config C KEY            print one config value (for run.sh)

What goes in, and how each part is labelled (`cbom:basis`):
  detected   algorithms a code scanner (CodeQL's cryptography inventory queries) found at a file and line;
  declared   what no scanner sees (JWT signing, random numbers, TLS clients, the platform), written down in a
             reviewed file with, for every entry, the source it refers to. `check` fails when that source is gone,
             and when the code uses a cryptographic module no entry or detection accounts for;
  image      the container image: CA trust store (summarised) and what was probed inside it.
The result says what the code CAN do, not what a running system negotiates.
"""

import argparse
import fnmatch
import hashlib
import json
import re
import subprocess  # nosec B404 - runs cyclonedx-cli only
import sys
import uuid
from pathlib import Path

SPEC = "1.7"
SCHEMA = "http://cyclonedx.org/schema/bom-1.7.schema.json"
INVENTORY_MARK = "quantum-readiness/cbom/"
NAMESPACE = uuid.UUID("6f1c7a0e-1b0c-4a52-9c57-3f1c4f7d2a10")
PLACEHOLDER = "TODO"

# ---- reading ------------------------------------------------------------------------------------------------------


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_config(path):
    path = Path(path)
    config = load_json(path)
    config["_root"] = path.resolve().parent.parent if "root" not in config else (path.parent / config["root"]).resolve()
    return config


def project_path(config, key):
    return config["_root"] / config[key]


def read_sarif(path):
    """-> [(rule, file, line, message)] for every result of every run."""
    out = []
    for run in load_json(path).get("runs", []):
        for result in run.get("results", []):
            loc = result["locations"][0]["physicalLocation"]
            uri = loc["artifactLocation"]["uri"]
            out.append((result["ruleId"], uri, loc.get("region", {}).get("startLine", 0), result["message"]["text"]))
    return out


def matches(path, patterns):
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(path, p.replace("**/", "")) for p in patterns)


def in_scope(config, path):
    scope = config["source"]
    return matches(path, scope["include"]) and not matches(path, scope.get("exclude", []))


# ---- detections (scanner results -> assets) ------------------------------------------------------------------------

CIPHERS = {"AES": "AES", "3DES": "3DES", "TRIPLEDES": "3DES", "DES3": "3DES", "DES": "DES", "CHACHA20": "ChaCha20",
           "CAMELLIA": "Camellia", "BLOWFISH": "Blowfish", "RC4": "RC4", "ARC4": "RC4", "CAST5": "CAST5", "IDEA": "IDEA",
           "SEED": "SEED", "SM4": "SM4", "RC2": "RC2"}


def hash_name(raw):
    """SHA384 -> SHA-384, SHA3_256 -> SHA3-256, MD5 -> MD5."""
    up = raw.upper().replace("_", "-")
    sha3 = re.fullmatch(r"SHA-?3-?(224|256|384|512)", up)
    if sha3:
        return f"SHA3-{sha3.group(1)}"
    found = re.fullmatch(r"SHA-?(\d+)(?:-?(\d+))?", up)
    if found and found.group(2):
        return f"SHA-{found.group(1)}/{found.group(2)}"
    return f"SHA-{found.group(1)}" if found else up


def cipher_parts(raw):
    """AES128 -> ('AES', 128); AES -> ('AES', None)."""
    up = raw.upper().replace("-", "").replace("_", "")
    found = re.fullmatch(r"([A-Z]+\d?[A-Z]*?)(\d{3})?", up)
    base, bits = (found.group(1), found.group(2)) if found else (up, None)
    return CIPHERS.get(base, base.title() if base else raw), int(bits) if bits else None


ALGORITHM = re.compile(r"algorithm (\S+?)(?: with key size \(in bits\) (\d+))?(?: with key config.*)?\s*$")


def message_algorithm(message):
    """'Use of algorithm SECP384R1 with key size (in bits) 384' -> ('SECP384R1', 384)."""
    found = ALGORITHM.search(message.splitlines()[0])
    if not found:
        return None, None
    return found.group(1), int(found.group(2)) if found.group(2) else None


def group_detections(results, config):
    """Scanner results in scope -> {(file, line): {kind: [value, ...]}} (one cipher with its mode and padding at a line)."""
    where = {}
    for rule, file, line, message in results:
        if INVENTORY_MARK not in rule or not in_scope(config, file):
            continue
        kind = rule.split(INVENTORY_MARK)[1]
        name, bits = message_algorithm(message)
        if name:
            where.setdefault((file, line), {}).setdefault(kind, []).append((name, bits))
    return where


def asset(name, primitive, **fields):
    return {"name": name, "primitive": primitive, **fields}


def location_assets(kinds):
    """The assets one source line stands for."""
    out = []
    ciphers = [cipher_parts(n) + (kind,) for kind in ("symmetric-encryption-algorithms", "authenticated-encryption-algorithms")
               for n, _ in kinds.get(kind, [])]
    modes = sorted({n.lower() for n, _ in kinds.get("block-cipher-mode", [])})
    pads = sorted({n.lower() for n, _ in kinds.get("symmetric-padding-schemes", [])})
    seen = set()
    for base, bits, kind in ciphers:
        for mode in modes or [None]:
            if (base, bits, mode) in seen:
                continue
            seen.add((base, bits, mode))
            label = "-".join(str(x) for x in (base, bits, mode.upper() if mode else None) if x)
            primitive = "ae" if kind.startswith("authenticated") or mode in ("gcm", "ccm") else "block-cipher"
            out.append(asset(label, primitive, bits=bits, mode=mode, padding=pads[0] if pads else None))
    for n, _ in kinds.get("hash-algorithms", []):
        out.append(asset(hash_name(n), "hash"))
    for n, _ in kinds.get("key-derivation", []):
        out.append(asset(n.upper(), "kdf"))
    for n, bits in kinds.get("elliptic-curve-algorithms", []):
        out.append(asset(n.lower(), "signature", curve=n.lower(), bits=bits))
    for n, _ in kinds.get("all-asymmetric-algorithms", []):
        if n.upper() not in ("SECP256R1", "SECP384R1", "SECP521R1") and not n.upper().startswith("SECP"):
            out.append(asset(n.upper(), "pke"))
    return out


def identity(a):
    return json.dumps([a["name"], a["primitive"], a.get("mode"), a.get("bits"), a.get("curve")])


def ref_for(prefix, key):
    return f"{prefix}:{hashlib.sha256(key.encode()).hexdigest()[:12]}"


def detected_assets(results, config):
    """-> {identity: asset with its occurrences} merged across locations."""
    merged = {}
    for (file, line), kinds in sorted(group_detections(results, config).items()):
        for a in location_assets(kinds):
            entry = merged.setdefault(identity(a), {**a, "occurrences": [], "basis": "detected"})
            entry["occurrences"].append((file, line))
    return merged


# ---- declarations ---------------------------------------------------------------------------------------------------


def read_requirements(config):
    pins = {}
    for name in config.get("requirements", []):
        for line in (config["_root"] / name).read_text(encoding="utf-8").splitlines():
            found = re.match(r"([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?==([^\s;#]+)", line.strip())
            if found:
                pins[found.group(1).lower().replace("_", "-")] = found.group(2)
    return pins


def source_found(config, source):
    """True when `source` ({file, contains | matches}) is still in the code."""
    path = config["_root"] / source["file"]
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    if "matches" in source:
        return re.search(source["matches"], text, re.M) is not None
    return source["contains"] in text


def line_of(config, source):
    text = (config["_root"] / source["file"]).read_text(encoding="utf-8", errors="replace")
    if "matches" in source:
        found = re.search(source["matches"], text, re.M)
        return text.count("\n", 0, found.start()) + 1 if found else 0
    index = text.find(source["contains"])
    return text.count("\n", 0, index) + 1 if index >= 0 else 0


def entry_problems(config, entry):
    sources = entry.get("sources", [])
    out = [] if sources or entry.get("provided_by") == "platform" else [f"{entry['id']}: no source reference"]
    out += [f"{entry['id']}: {src['file']} no longer contains {src.get('contains') or src.get('matches')!r}"
            for src in sources if not source_found(config, src)]
    if PLACEHOLDER in json.dumps(entry):
        out.append(f"{entry['id']}: still has a {PLACEHOLDER}")
    return out


def declared_problems(config, declared):
    """What is wrong with the declarations themselves: a source that is gone, a missing source, an unreviewed TODO."""
    problems = [p for entry in declared["assets"] for p in entry_problems(config, entry)]
    problems += [f"annotation {note['name']} in {note['file']}: the code it refers to is gone"
                 for note in declared.get("annotations", []) if not source_found(config, note)]
    return problems


def dependency_problems(config, declared):
    """Every direct dependency must be reviewed: either it provides cryptography (an entry) or it is listed as not."""
    known = {d["name"].lower().replace("_", "-") for d in declared.get("dependencies", [])}
    pins = read_requirements(config)
    out = [f"dependency {name} is in requirements but not reviewed in the declarations" for name in sorted(set(pins) - known)]
    out += [f"dependency {name} is reviewed in the declarations but no longer required" for name in sorted(known - set(pins))]
    return out


def tripwire_hits(config):
    """-> [(file, module)] for every cryptographic module a first-party file imports or uses."""
    pattern = re.compile(r"^\s*(?:import|from)\s+(" + "|".join(re.escape(m) for m in config["tripwire"]["modules"]) + r")\b",
                         re.M)
    calls = [(re.compile(c["matches"]), c["name"]) for c in config["tripwire"].get("calls", [])]
    hits = set()
    for path in sorted(config["_root"].rglob("*.py")):
        rel = path.relative_to(config["_root"]).as_posix()
        if not in_scope(config, rel):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        hits.update((rel, m.group(1)) for m in pattern.finditer(text))
        hits.update((rel, name) for rx, name in calls if rx.search(text))
    return sorted(hits)


def covered(hit, declared, config, detected_files):
    file, module = hit
    for entry in declared["assets"]:
        for src in entry.get("sources", []):
            if src["file"] == file and module in src.get("covers", []):
                return True
    if module in config["tripwire"].get("detected_covers", []) and (detected_files is None or file in detected_files):
        return True
    return any(r["file"] == file and r["module"] == module for r in config["tripwire"].get("reviewed", []))


def tripwire_problems(config, declared, detected):
    """`detected` None means no scanner ran: the modules a scanner would account for are then taken as accounted for."""
    files = None if detected is None else {f for a in detected.values() for f, _ in a["occurrences"]}
    return [f"{file} uses {module}, which no declaration covers, no detection explains and no review excuses"
            for file, module in tripwire_hits(config) if not covered((file, module), declared, config, files)]


# ---- building ---------------------------------------------------------------------------------------------------------

PROP = "cbom:"


def props(**values):
    return [{"name": PROP + k.replace("_", "-"), "value": str(v)} for k, v in sorted(values.items()) if v not in (None, "")]


def algorithm_component(a, ref, basis, extra_props, occurrences):
    algo = {"primitive": a["primitive"]}
    if a.get("bits"):
        algo["parameterSetIdentifier"] = str(a["bits"])
    for key in ("mode", "padding", "curve"):
        if a.get(key):
            algo[key] = a[key]
    if a.get("functions"):
        algo["cryptoFunctions"] = a["functions"]
    comp = {"type": "cryptographic-asset", "bom-ref": ref, "name": a["name"],
            "cryptoProperties": {"assetType": "algorithm", "algorithmProperties": algo}}
    if a.get("description"):
        comp["description"] = a["description"]
    if occurrences:
        comp["evidence"] = {"occurrences": [{"location": f, **({"line": n} if n else {})} for f, n in sorted(set(occurrences))]}
    comp["properties"] = sorted(extra_props + props(basis=basis), key=lambda p: p["name"])
    return comp


def protocol_component(entry, ref, occurrences):
    proto = {"type": entry.get("protocol", "other")}
    if entry.get("version"):
        proto["version"] = entry["version"]
    comp = {"type": "cryptographic-asset", "bom-ref": ref, "name": entry["name"],
            "cryptoProperties": {"assetType": "protocol", "protocolProperties": proto}}
    if entry.get("description"):
        comp["description"] = entry["description"]
    if occurrences:
        comp["evidence"] = {"occurrences": [{"location": f, **({"line": n} if n else {})} for f, n in sorted(set(occurrences))]}
    return comp


def material_component(entry, ref, occurrences):
    mat = {"type": entry.get("material", "other")}
    if entry.get("bits"):
        mat["size"] = int(entry["bits"])
    comp = {"type": "cryptographic-asset", "bom-ref": ref, "name": entry["name"],
            "cryptoProperties": {"assetType": "related-crypto-material", "relatedCryptoMaterialProperties": mat}}
    if entry.get("description"):
        comp["description"] = entry["description"]
    if occurrences:
        comp["evidence"] = {"occurrences": [{"location": f, **({"line": n} if n else {})} for f, n in sorted(set(occurrences))]}
    return comp


def absorb(entry, detected):
    """The detected occurrences a declaration refines (matched by file and name) -> [(identity, (file, line))]."""
    taken = []
    for refine in entry.get("refines", []):
        for key, det in detected.items():
            if det["name"] == refine["name"]:
                taken += [(key, occ) for occ in det["occurrences"] if occ[0] == refine["file"]]
    return taken


def declared_component(entry, config, detected):
    """-> (component, [(identity, occurrence)] of detections it absorbed)."""
    ref = "decl:" + entry["id"]
    occurrences = [(s["file"], line_of(config, s)) for s in entry.get("sources", []) if source_found(config, s)]
    absorbed = absorb(entry, detected)
    occurrences += [occ for _, occ in absorbed]
    kind = entry.get("assetType", "algorithm")
    basis = "declared+detected" if absorbed else "declared"
    if kind == "protocol":
        comp = protocol_component(entry, ref, occurrences)
    elif kind == "related-crypto-material":
        comp = material_component(entry, ref, occurrences)
    else:
        a = {"name": entry["name"], "primitive": entry["primitive"], "bits": entry.get("bits"), "mode": entry.get("mode"),
             "padding": entry.get("padding"), "curve": entry.get("curve"), "functions": entry.get("functions"),
             "description": entry.get("description")}
        comp = algorithm_component(a, ref, basis, [], occurrences)
    comp.setdefault("properties", [])
    comp["properties"] = sorted(comp["properties"] + props(
        **({"basis": basis} if kind != "algorithm" else {}), purpose=entry.get("purpose"), use=entry.get("use"),
        provided_by=entry.get("provided_by", "application"), **entry.get("properties", {})), key=lambda p: p["name"])
    return comp, absorbed


def library_components(config, declared):
    pins = read_requirements(config)
    out = []
    for dep in declared.get("dependencies", []):
        key = dep["name"].lower().replace("_", "-")
        if key in pins and dep.get("crypto"):
            out.append({"type": "library", "bom-ref": f"pkg:pypi/{key}@{pins[key]}", "name": dep["name"], "version": pins[key],
                        "purl": f"pkg:pypi/{key}@{pins[key]}",
                        "properties": props(crypto=dep["crypto"], reviewed_in="requirements")})
    return out


def annotate(comp, annotations, config):
    """Say what each occurrence of a detected asset is for (`annotations` of the declarations)."""
    for occ in comp.get("evidence", {}).get("occurrences", []):
        for note in annotations:
            if note["file"] == occ["location"] and note["name"] == comp["name"] and source_found(config, note):
                occ["additionalContext"] = note["purpose"]


def build_components(config, declared, results):
    detected = detected_assets(results, config)
    comps, refs_for_id, absorbed_all = [], {}, set()
    for entry in declared["assets"]:
        comp, absorbed = declared_component(entry, config, detected)
        absorbed_all.update((key, tuple(occ)) for key, occ in absorbed)
        comps.append(comp)
        refs_for_id[entry["id"]] = comp["bom-ref"]
    for key, det in detected.items():
        left = [occ for occ in det["occurrences"] if (key, tuple(occ)) not in absorbed_all]
        if left:
            comp = algorithm_component(det, ref_for("det", key), "detected", [], left)
            annotate(comp, declared.get("annotations", []), config)
            comps.append(comp)
    return comps, refs_for_id


def dependency_graph(config, declared, comps, refs_for_id):
    graph = {}
    for entry in declared["assets"]:
        if entry.get("uses"):
            graph[refs_for_id[entry["id"]]] = sorted(refs_for_id[u] for u in entry["uses"])
    for dep in declared.get("dependencies", []):
        pins = read_requirements(config)
        key = dep["name"].lower().replace("_", "-")
        if key in pins and dep.get("provides"):
            graph[f"pkg:pypi/{key}@{pins[key]}"] = sorted(refs_for_id[i] for i in dep["provides"])
    app = "application"
    graph[app] = sorted(c["bom-ref"] for c in comps if c["type"] == "cryptographic-asset")
    return [{"ref": r, "dependsOn": d} for r, d in sorted(graph.items())]


def sort_key(comp):
    return (comp["type"], comp["name"].lower(), comp["bom-ref"])


def assemble(config, declared, results, tools, image_components=()):
    comps, refs_for_id = build_components(config, declared, results)
    comps += list(image_components)
    libs = library_components(config, declared)
    graph = dependency_graph(config, declared, comps + libs, refs_for_id)
    components = sorted(comps + libs, key=sort_key)
    scope = ("What this software and its dependencies can do cryptographically, from source analysis and reviewed "
             "declarations. It is not a record of what a running system negotiates.")
    bom = {"$schema": SCHEMA, "bomFormat": "CycloneDX", "specVersion": SPEC, "version": 1,
           "metadata": {"component": {"type": "application", "bom-ref": "application", "name": config["name"]},
                        "tools": {"components": sorted(tools, key=lambda t: t["name"])},
                        "properties": props(scope=scope, kind="capability")},
           "components": components, "dependencies": graph}
    bom["serialNumber"] = "urn:uuid:" + str(uuid.uuid5(NAMESPACE, json.dumps(bom, sort_keys=True)))
    return {k: bom[k] for k in ("$schema", "bomFormat", "specVersion", "serialNumber", "version", "metadata", "components",
                                 "dependencies")}


def dump(bom):
    return json.dumps(bom, indent=2, ensure_ascii=False) + "\n"


# ---- image ---------------------------------------------------------------------------------------------------------------


def fold_image_scan(raw):
    """A CBOMkit-theia scan of an image -> components: its non-certificate findings are kept as they are, and the
    certificates (hundreds of public CA roots) become one trust-store summary."""
    certs, kept, signed_with = {}, [], {}
    algos = {c["bom-ref"]: c for c in raw.get("components", []) if c.get("cryptoProperties", {}).get("assetType") == "algorithm"}
    for comp in raw.get("components", []):
        kind = comp.get("cryptoProperties", {}).get("assetType")
        if kind == "certificate":
            certs[comp["name"]] = comp
            for rel in comp["cryptoProperties"]["certificateProperties"].get("relatedCryptographicAssets", []):
                target = algos.get(rel["ref"], {}).get("name", "")
                if target.startswith(("RSA-", "ECDSA", "EC-")):
                    signed_with[comp["name"]] = target
        elif kind == "protocol":
            kept.append(comp)
    tally = {}
    for name in certs:
        label = signed_with.get(name, "unknown")
        tally[label] = tally.get(label, 0) + 1
    summary = {"type": "cryptographic-asset", "bom-ref": "image:trust-store", "name": "CA trust store of the image",
               "description": "Public CA roots the image trusts for TLS clients (one entry for the whole store).",
               "cryptoProperties": {"assetType": "related-crypto-material", "relatedCryptoMaterialProperties": {"type": "other"}},
               "properties": props(basis="image", roots=len(certs), **{f"roots_signed_with_{k.lower()}": v for k, v in sorted(tally.items())})}
    return [summary] + [{**c, "bom-ref": ref_for("image", c["bom-ref"] + c["name"]), "properties": props(basis="image")}
                        for c in kept]


def probe_components(probe):
    return [{"type": "library", "bom-ref": f"image:probe:{k}", "name": k, "version": str(v), "properties": props(basis="image")}
            for k, v in sorted(probe.items())]


# ---- gate ---------------------------------------------------------------------------------------------------------------


def components_of(bom):
    return [c for c in bom["components"] if c["type"] == "cryptographic-asset"]


def pget(comp, name, default=""):
    return next((p["value"] for p in comp.get("properties", []) if p["name"] == PROP + name), default)


def algo_of(comp):
    return comp["cryptoProperties"].get("algorithmProperties", {})


def asset_files(comp):
    return sorted({o["location"] for o in comp.get("evidence", {}).get("occurrences", [])})


def key_bits(comp, policy):
    """The strength in bits: a known curve's own size, else the declared parameter."""
    algo = algo_of(comp)
    named = policy["curve_bits"].get(algo.get("curve", "").lower())
    if named:
        return named
    return int(algo["parameterSetIdentifier"]) if algo.get("parameterSetIdentifier") else None


def check_algorithm(comp, policy):
    """-> [(rule, text)] this algorithm breaks."""
    algo, name, out = algo_of(comp), comp["name"].lower(), []
    primitive = algo.get("primitive", "")
    if primitive == "hash" and name in policy["weak_hashes"]:
        out.append(("weak-hash", f"{comp['name']} is a broken or deprecated hash"))
    if any(name == c or name.startswith(c + "-") for c in policy["weak_ciphers"]):
        out.append(("weak-cipher", f"{comp['name']} is a broken or deprecated cipher"))
    if algo.get("mode", "").lower() in policy["weak_modes"]:
        out.append(("weak-mode", f"{comp['name']} uses a mode that leaks structure"))
    if algo.get("mode", "").lower() in policy["review_modes"]:
        out.append(("review-mode", f"{comp['name']}: confirm the data is authenticated separately"))
    bits = key_bits(comp, policy)
    floor = policy["min_bits"].get(name.split("-")[0].lower() if not algo.get("curve") else "ec")
    if floor and bits is not None and bits < floor:
        out.append(("small-key", f"{comp['name']} with {bits} bits is below {floor}"))
    if floor and bits is None and not algo.get("curve") and primitive in ("pke", "signature"):
        out.append(("unknown-key-size", f"{comp['name']}: key size not known"))
    if algo.get("curve", "").lower() in policy["weak_curves"]:
        out.append(("weak-curve", f"curve {algo['curve']} is too small"))
    return out


def check_protocol(comp, policy):
    out = []
    proto = comp["cryptoProperties"].get("protocolProperties", {})
    versions = {v for v in re.split(r"[,\s]+", pget(comp, "min-version") + " " + proto.get("version", "")) if v}
    if versions & set(policy["old_protocol_versions"]):
        out.append(("old-protocol", f"{comp['name']} allows a protocol version that is withdrawn"))
    if pget(comp, "transport") in policy["plaintext_values"]:
        out.append(("plaintext", f"{comp['name']} can be used without transport encryption"))
    if pget(comp, "tls-verify") == "false":
        out.append(("unverified-tls", f"{comp['name']} does not verify the peer's certificate"))
    return out


def findings(bom, policy):
    out = []
    for comp in components_of(bom):
        kind = comp["cryptoProperties"]["assetType"]
        found = check_algorithm(comp, policy) if kind == "algorithm" else check_protocol(comp, policy) if kind == "protocol" else []
        if pget(comp, "rng") == "insecure":
            found.append(("insecure-random", f"{comp['name']} is not a cryptographic random source"))
        out += [{"rule": r, "severity": policy["severity"].get(r, "fail"), "asset": comp["name"], "files": asset_files(comp), "text": t}
                for r, t in found]
    return out


def alert_findings(results, config):
    """Scanner alerts (anything that is not an inventory result) in scope."""
    return [{"rule": rule, "severity": "fail", "asset": f"{file}:{rule}", "files": [file], "text": message.splitlines()[0]}
            for rule, file, _, message in results if INVENTORY_MARK not in rule and in_scope(config, file)]


def finding_key(f):
    return (f["rule"], f["asset"], tuple(f["files"]))


def entry_key(e):
    return (e["rule"], e["asset"], tuple(sorted(e["files"])))


def gate(config, bom, results, update=False):
    policy = load_json(Path(__file__).with_name("policy.json"))
    current = findings(bom, policy) + alert_findings(results, config)
    path = project_path(config, "baseline")
    baseline = load_json(path)["accepted"] if path.exists() else []
    accepted = {entry_key(e): e for e in baseline}
    failing = [f for f in current if f["severity"] == "fail"]
    new = [f for f in failing if finding_key(f) not in accepted]
    stale = [e for e in baseline if entry_key(e) not in {finding_key(f) for f in failing}]
    undocumented = [e for e in baseline if not e.get("justification") or PLACEHOLDER in e["justification"]]
    for f in current:
        if f["severity"] != "fail":
            print(f"note  {f['rule']}: {f['text']} ({', '.join(f['files'][:2])})")
    if update:
        keep = [accepted.get(finding_key(f)) or {"rule": f["rule"], "asset": f["asset"], "files": f["files"],
                                                 "justification": f"{PLACEHOLDER}: say why this is acceptable"} for f in failing]
        path.write_text(json.dumps({"accepted": sorted(keep, key=lambda e: (e["rule"], e["asset"]))}, indent=2) + "\n", encoding="utf-8")
        print(f"baseline written: {len(keep)} accepted findings (new ones need a justification)")
        return 0
    for f in new:
        print(f"FAIL  {f['rule']}: {f['text']} ({', '.join(f['files'][:3])})")
    for e in undocumented:
        print(f"FAIL  baseline entry {e['rule']} / {e['asset']} has no justification")
    for e in stale:
        print(f"note  baseline entry {e['rule']} / {e['asset']} no longer applies: remove it")
    print(f"gate: {len(failing)} findings, {len(failing) - len(new)} accepted in the baseline, {len(new)} new")
    return 1 if new or undocumented else 0


# ---- commands ---------------------------------------------------------------------------------------------------------------


def read_tools(config):
    tools = [{"type": "application", "name": "cbom.py", "version": "1"}]
    for name, version in sorted(config.get("tools", {}).items()):
        tools.append({"type": "application", "name": name, "version": version})
    return tools


def cmd_build(args):
    config = load_config(args.config)
    declared = load_json(project_path(config, "declared"))
    results = read_sarif(args.sarif)
    extra = []
    if args.image_scan:
        extra += load_json(args.image_scan)["components"]
    if args.image_probe:
        extra += probe_components(load_json(args.image_probe))
    bom = assemble(config, declared, results, read_tools(config), extra)
    out = Path(args.output) if args.output else project_path(config, "output")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dump(bom), encoding="utf-8")
    print(f"{out}: {len(components_of(bom))} cryptographic assets, {len(bom['components']) - len(components_of(bom))} libraries")
    return 0


def check_problems(config, detected=None):
    """Everything the declarations, the dependencies and the tripwire find wrong, without needing a scanner."""
    declared = load_json(project_path(config, "declared"))
    return declared_problems(config, declared) + dependency_problems(config, declared) + tripwire_problems(config, declared, detected)


def cmd_check(args):
    config = load_config(args.config)
    detected = detected_assets(read_sarif(args.sarif), config) if args.sarif else None
    problems = check_problems(config, detected)
    for p in problems:
        print("FAIL ", p)
    print(f"check: {len(problems)} problems")
    return 1 if problems else 0


def cmd_gate(args):
    config = load_config(args.config)
    bom = load_json(args.cbom) if args.cbom else load_json(project_path(config, "output"))
    return gate(config, bom, read_sarif(args.sarif) if args.sarif else [], args.update_baseline)


def cmd_validate(args):
    tool = args.cli or "cyclonedx"
    run = subprocess.run([tool, "validate", "--input-file", args.file, "--input-format", "json", "--input-version", "v1_7",
                          "--fail-on-errors"], capture_output=True, text=True, check=False)  # nosec B603 - fixed arguments
    print((run.stdout + run.stderr).strip())
    return run.returncode


def cmd_image_fold(args):
    Path(args.out).write_text(json.dumps({"components": fold_image_scan(load_json(args.scan))}, indent=2) + "\n", encoding="utf-8")
    return 0


def cmd_config_get(args):
    value = load_config(args.config)
    for part in args.key.split("."):
        value = value[part]
    print("\n".join(value) if isinstance(value, list) else value)
    return 0


def parser():
    top = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = top.add_subparsers(dest="command", required=True)
    for name, func in (("build", cmd_build), ("check", cmd_check), ("gate", cmd_gate), ("validate", cmd_validate),
                       ("image-fold", cmd_image_fold), ("config-get", cmd_config_get)):
        p = sub.add_parser(name)
        p.set_defaults(func=func)
        if name != "validate" and name != "image-fold":
            p.add_argument("--config", required=True)
        if name in ("build", "check", "gate"):
            p.add_argument("--sarif", required=name == "build")
        if name == "build":
            p.add_argument("--output")
            p.add_argument("--image-scan")
            p.add_argument("--image-probe")
        if name == "gate":
            p.add_argument("--cbom")
            p.add_argument("--update-baseline", action="store_true")
        if name == "validate":
            p.add_argument("--file", required=True)
            p.add_argument("--cli")
        if name == "image-fold":
            p.add_argument("--scan", required=True)
            p.add_argument("--out", required=True)
        if name == "config-get":
            p.add_argument("key")
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
