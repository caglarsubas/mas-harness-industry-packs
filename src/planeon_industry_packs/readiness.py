"""Tenant data-readiness evaluator: `harness-pack readiness-evaluate <pack_root> --input <dir> --evaluation-time <instant>`.

The evaluator reads a tenant input directory that holds a v1alpha1 SourceInventory (`source-inventory.json`) and the
data members it names, measures each source against the record types the pack declares, and judges the measurements
against the DataReadinessPolicy of the pack at the fixed UTC instant the caller gives. It never reads the wall clock.
It fails closed on a symbolic link, a non-regular file or a path that escapes the input directory. It runs no network
call, subprocess or connector, and it never imports the repository's `ci/` handlers.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path, PurePosixPath
from typing import Any

from .canonical import canonical_json_bytes
from .io import inventory as pack_files
from .io import load_structured
from .loader import ValidatedPack, load_pack
from .rules import is_structured, validate_static_data

INVENTORY_NAME = "source-inventory.json"
INVENTORY_IDENTITY = ("harness.planeon.ai/source-inventory/v1alpha1", "SourceInventory")
INVENTORY_FIELDS = {"apiVersion", "kind", "id", "stage", "synthetic", "sources"}
SOURCE_FIELDS = {"id", "sourceClass", "ownerRole", "custodianRole", "classification", "dataPaths", "evidenceIds", "description"}
POLICY_KIND = "DataReadinessPolicy"
RECORD_TYPES_KIND = "DataRecordTypes"
DECLARATION_FIELDS = {"apiVersion", "kind", "id", "stage", "synthetic", "sourceClasses"}
RECORD_TYPE_FIELDS = {"recordType", "fields", "identityField", "requiredFields", "instantFields", "observationTimeField", "references"}
REFERENCE_FIELDS = {"field", "recordType", "identityField"}
MINIMUM_METRICS = ("completeness", "classificationCoverage", "provenanceCoverage")
MAXIMUM_METRICS = ("freshnessMinutes", "duplicateRate")
METRIC_CODES = {
    "completeness": ("COMPLETENESS_NEEDS_INPUT", "INCOMPLETE_DATA"),
    "freshnessMinutes": ("FRESHNESS_NEEDS_INPUT", "STALE_DATA"),
    "duplicateRate": ("DUPLICATE_RATE_NEEDS_INPUT", "DUPLICATE_DATA"),
    "classificationCoverage": ("CLASSIFICATION_NEEDS_INPUT", "UNCLASSIFIED_DATA"),
    "provenanceCoverage": ("PROVENANCE_NEEDS_INPUT", "UNPROVENANCED_DATA"),
}
MISSING_CODE = "MISSING_DATA"
RECONCILIATION_CODE = "DATA_RECONCILIATION_MISMATCH"
PERSONAL_DATA_CODE = "PERSONAL_DATA_FORBIDDEN"
MUTATION_BUILDER = "luhn-valid-16-digit-run"
EVIDENCE = {"published": False, "runtimeEvidence": False, "assuranceEvidence": False, "tenantAcceptance": False}
TIME_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
BOUND = re.compile(r"[0-9]+(?:\.[0-9]+)?")
IBAN_CANDIDATE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2}(?:[A-Z0-9]{11,30}|(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,3})?)(?![A-Za-z0-9])")
DIGIT_RUN = re.compile(r"(?<![0-9])[0-9](?:[ -]?[0-9]){12,18}(?![0-9])")
QUANTUM = Decimal("0.0001")


class ReadinessInputError(ValueError):
    """The input directory is refused; the evaluator fails closed and produces no verdict."""


# --- input reading (fail closed) -------------------------------------------------------------------------------------


@contextmanager
def _reading(name: str) -> Iterator[None]:
    """The one rule for input that cannot be read, decoded or parsed: refused by its name, never with its content.

    It stands only around reading and parsing calls. There, ValueError is a path with a null byte, bytes that are not UTF-8,
    a lone surrogate, text that is not JSON, a number too long to convert, a doubled key or column, a number that is not
    finite, or a null byte in a table or a text; RecursionError is nesting too deep to parse.
    """
    try:
        yield
    except (OSError, ValueError, RecursionError, csv.Error) as exc:
        raise ReadinessInputError(f"input cannot be read, decoded or parsed: {name}") from exc


def _text(name: str, data: bytes) -> str:
    with _reading(name):
        return data.decode("utf-8")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a key is doubled")
    return result


def _json(name: str, text: str) -> Any:
    with _reading(name):
        value = json.loads(text, object_pairs_hook=_unique)
        # Refuses NaN and the infinities (1e999 too); an escaped lone surrogate has no UTF-8 form.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return value


def _decoded(value: Any) -> list[str]:
    """Every key and every plain value of a decoded JSON value as text; a loop, so that nesting cannot exhaust the stack."""
    found, pending = [], [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            found.extend(item)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
        else:
            found.append(str(item))
    return found


def _checked_directory(path: Path) -> Path:
    try:
        mode = os.lstat(path).st_mode
    except OSError as exc:
        raise ReadinessInputError("input directory is absent") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise ReadinessInputError("input directory is not a plain directory")
    return path.resolve(strict=True)


def _safe_member(base: Path, relative: Any) -> Path | None:
    """Return the regular file at `relative` under `base`, None when it is absent; refuse links and escapes."""
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ReadinessInputError("input path is not a relative POSIX path")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in relative.split("/")):
        raise ReadinessInputError("input path escapes the input directory")
    current = base
    for index, part in enumerate(pure.parts):
        current = current / part
        with _reading(relative):
            try:
                mode = os.lstat(current).st_mode
            except FileNotFoundError:
                return None
        if stat.S_ISLNK(mode):
            raise ReadinessInputError("input path is a symbolic link")
        last = index == len(pure.parts) - 1
        if last and not stat.S_ISREG(mode):
            raise ReadinessInputError("input path is not a regular file")
        if not last and not stat.S_ISDIR(mode):
            raise ReadinessInputError("input path parent is not a directory")
    with _reading(relative):
        resolved = current.resolve(strict=True)
    if resolved != base and base not in resolved.parents:
        raise ReadinessInputError("input path escapes the input directory")
    return current


def _read_regular(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ReadinessInputError("input path is not a regular file")
        chunks = []
        while True:
            chunk = os.read(descriptor, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(descriptor)
    return b"".join(chunks)


# --- structural personal-data scan (own implementation; the ci/ scanner is never imported) -------------------------


def _luhn_valid(digits: str) -> bool:
    total = 0
    for position, character in enumerate(reversed(digits)):
        value = int(character)
        if position % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _iban_valid(candidate: str) -> bool:
    compact = candidate.replace(" ", "")
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    return int("".join(str(int(character, 36)) for character in rearranged)) % 97 == 1


def personal_data_hits(text: str) -> list[str]:
    """Mod-97-valid IBAN shapes and Luhn-valid 13-19 digit runs (single spaces or hyphens allowed between digits)."""
    found = {match.group(0) for match in IBAN_CANDIDATE.finditer(text) if _iban_valid(match.group(0))}
    for match in DIGIT_RUN.finditer(text):
        digits = re.sub(r"[ -]", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_valid(digits):
            found.add(match.group(0))
    return sorted(found)


def luhn_run(length: int = 16) -> str:
    """A Luhn-valid decimal run computed at run time (never a committed literal), for the disallowed-data mutation."""
    body = [(3 * index + 7) % 10 for index in range(length - 1)]
    for check in range(10):
        candidate = "".join(str(item) for item in body) + str(check)
        if _luhn_valid(candidate):
            return candidate
    raise AssertionError("no Luhn check digit")


# --- members and measurements ---------------------------------------------------------------------------------------


def _time(value: Any) -> datetime:
    if not isinstance(value, str) or not TIME_PATTERN.match(value):
        raise ReadinessInputError("time is not ISO 8601 UTC")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ReadinessInputError("time is not a valid calendar instant") from exc


def _blank(value: Any) -> bool:
    return isinstance(value, str) and not value.strip()


def _usable_identity(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _names(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value) and len(value) == len(set(value))


def _member_records(path: str, text: str) -> tuple[list[dict[str, Any]], str]:
    """The member's records, and the text for the personal-data scan: as written, then every decoded JSON key and value."""
    values: list[Any] = []
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix in {".csv", ".md", ".txt"} and "\0" in text:
        with _reading(path):
            raise ValueError("a null byte")
    if suffix == ".json":
        value = _json(path, text)
        records = value.get("records") if isinstance(value, dict) else None
        values = [value]
    elif suffix == ".jsonl":
        records = values = [_json(path, line) for line in text.splitlines() if line.strip()]
    elif suffix == ".csv":
        with _reading(path):
            reader = csv.DictReader(io.StringIO(text))
            if len(set(reader.fieldnames or [])) != len(reader.fieldnames or []):
                raise ValueError("a column is doubled")
            records = [dict(row) for row in reader]
    elif suffix in {".md", ".txt"}:
        records = [{"document": path, "text": text}] if text.strip() else []
    else:
        raise ReadinessInputError("data member type is not supported")
    if not isinstance(records, list) or not all(isinstance(item, dict) and item for item in records):
        raise ReadinessInputError("data member records are not objects")
    return records, "\n".join([text, *_decoded(values)])


def _record_types(declaration: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Validate the pack's record-type declaration; return the record types of each source class."""
    if set(declaration) != DECLARATION_FIELDS or not isinstance(declaration["sourceClasses"], dict):
        raise ReadinessInputError("record-type declaration fields are not closed")
    classes = declaration["sourceClasses"]
    if not all(isinstance(items, list) for items in classes.values()):
        raise ReadinessInputError("record types of a source class are not a list")
    declared: dict[str, dict[str, Any]] = {}
    for item in (item for items in classes.values() for item in items):
        if not isinstance(item, dict) or set(item) != RECORD_TYPE_FIELDS or not isinstance(item["recordType"], str) or _blank(item["recordType"]):
            raise ReadinessInputError("record type fields are not closed")
        name = item["recordType"]
        if name in declared:
            raise ReadinessInputError(f"record type is declared twice: {name}")
        if not all(_names(item[key]) for key in ("fields", "requiredFields", "instantFields")) or not isinstance(item["references"], list):
            raise ReadinessInputError(f"record type field lists are not usable: {name}")
        observation = item["observationTimeField"]
        named = [item["identityField"], *item["requiredFields"], *item["instantFields"], *([] if observation is None else [observation])]
        if any(field not in item["fields"] for field in named) or (observation is not None and observation not in item["instantFields"]):
            raise ReadinessInputError(f"record type names a field outside its field set: {name}")
        if observation is None and item["instantFields"]:
            raise ReadinessInputError(f"record type declares instants but no observation time: {name}")
        declared[name] = item
    for name, item in declared.items():
        for reference in item["references"]:
            if not isinstance(reference, dict) or set(reference) != REFERENCE_FIELDS or reference["field"] not in item["fields"]:
                raise ReadinessInputError(f"record type reference is not usable: {name}")
            target = declared.get(reference["recordType"]) if isinstance(reference["recordType"], str) else None
            if target is None or reference["identityField"] != target["identityField"]:
                raise ReadinessInputError(f"record type reference names no declared type and identity: {name}")
    return classes


def _bind(path: str, rows: list[dict[str, Any]], types: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one record type of the source's class whose fields cover the member's keys; None for a member without rows."""
    if not rows:
        return None
    keys = {key for row in rows for key in row}
    found = [item for item in types if keys <= set(item["fields"])]
    if len(found) != 1:
        raise ReadinessInputError(f"data member binds to {len(found)} declared record types: {path}")
    return found[0]


def _identity(path: str, row: dict[str, Any], record_type: dict[str, Any]) -> str:
    value = row.get(record_type["identityField"])
    if not _usable_identity(value):
        raise ReadinessInputError(f"a record has no usable identity: {path}")
    return value


def _check_instants(path: str, row: dict[str, Any], record_type: dict[str, Any], evaluation_time: datetime) -> None:
    """Every declared instant is present, valid and not after the evaluation instant; no other field holds a time."""
    for field in record_type["instantFields"]:
        try:
            moment = _time(row.get(field))
        except ReadinessInputError as exc:
            raise ReadinessInputError(f"{exc}: {field} in {path}") from exc
        if moment > evaluation_time:
            raise ReadinessInputError(f"a record's time is after the evaluation instant: {field} in {path}")
    for field, value in row.items():
        if field not in record_type["instantFields"] and isinstance(value, str) and TIME_PATTERN.match(value):
            raise ReadinessInputError(f"a field that is not declared as an instant holds a time: {field} in {path}")


def _complete(row: dict[str, Any], record_type: dict[str, Any]) -> bool:
    return all(field in row for field in record_type["requiredFields"]) and not any(value is None or _blank(value) for value in row.values())


def _measure(source: dict[str, Any], members: dict[str, list[dict[str, Any]] | None], types: list[dict[str, Any]],
             evaluation_time: datetime) -> dict[str, Any]:
    observed = complete = 0
    identities: dict[str, list[str]] = {}
    times: list[datetime] = []
    references: list[tuple[str, Any]] = []
    for path in source["dataPaths"]:
        rows = members[path] or []
        record_type = _bind(path, rows, types)
        if record_type is None:
            continue
        for row in rows:
            identities.setdefault(record_type["recordType"], []).append(_identity(path, row, record_type))
            _check_instants(path, row, record_type, evaluation_time)
            if record_type["observationTimeField"] is not None:
                times.append(_time(row[record_type["observationTimeField"]]))
            references.extend((item["recordType"], row.get(item["field"])) for item in record_type["references"])
            complete += _complete(row, record_type)
        observed += len(rows)
    return {
        "counts": {
            "expectedObservationCount": observed,
            "observedRecordCount": observed,
            "nonnullRequiredFieldCount": complete,
            "duplicateObservationCount": sum(len(values) - len(set(values)) for values in identities.values()),
            "classifiedObservationCount": 0 if _blank(source["classification"]) else observed,
            "provenancedObservationCount": observed if source["evidenceIds"] else 0,
        },
        "absentMember": any(members[path] is None for path in source["dataPaths"]),
        "latest": max(times) if times else None,
        "identities": identities,
        "references": references,
    }


# --- the decision (shared with the equivalence test on the nine readiness fixtures) ----------------------------------


def _bounds(entry: dict[str, Any], name: str) -> tuple[Decimal, Decimal]:
    metric = entry["metrics"][name]
    if name in MINIMUM_METRICS:
        return Decimal(metric["passMinimum"]), Decimal(metric["warnMinimum"])
    return Decimal(metric["passMaximum"]), Decimal(metric["warnMaximum"])


def _check_policy(policy: dict[str, Any], source_class: Any) -> None:
    """Refuse a policy that does not define exactly the five metrics of `source_class` with usable, ordered bounds."""
    classes = policy.get("sourceClasses")
    entry = classes.get(source_class) if isinstance(classes, dict) and isinstance(source_class, str) else None
    if entry is None:
        raise ReadinessInputError("source class is not in the readiness policy")
    metrics = entry.get("metrics") if isinstance(entry, dict) else None
    if not isinstance(metrics, dict) or set(metrics) != set(METRIC_CODES):
        raise ReadinessInputError(f"readiness policy metrics are not the five documented ones: {source_class}")
    for name, metric in metrics.items():
        minimum = name in MINIMUM_METRICS
        names = ("passMinimum", "warnMinimum") if minimum else ("passMaximum", "warnMaximum")
        if not isinstance(metric, dict) or set(metric) != set(names) or not all(isinstance(item, str) and BOUND.fullmatch(item) for item in metric.values()):
            raise ReadinessInputError(f"readiness policy bounds are not plain decimals: {source_class} {name}")
        first, second = _bounds(entry, name)
        if (first < second if minimum else first > second) or (name != "freshnessMinutes" and max(first, second) > 1):
            raise ReadinessInputError(f"readiness policy bounds are out of order or range: {source_class} {name}")


def decide(policy: dict[str, Any], source_class: str, evaluation_time: datetime, counts: dict[str, int],
           latest: datetime | None, unresolved: int, personal_data: bool,
           absent_member: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Judge one source's measurements against the policy; returns the decision and the per-metric detail."""
    entry = policy["sourceClasses"].get(source_class)
    if entry is None:
        raise ReadinessInputError("source class is not in the readiness policy")
    observed = counts["observedRecordCount"]
    if observed == 0:
        return {"status": "FAIL", "reasonCodes": [MISSING_CODE]}, {}
    expected = counts["expectedObservationCount"]
    if expected == 0 or counts["nonnullRequiredFieldCount"] > expected or latest is None or latest > evaluation_time:
        raise ReadinessInputError("measurements are inconsistent")
    values = {
        "completeness": Decimal(counts["nonnullRequiredFieldCount"]) / Decimal(expected),
        "freshnessMinutes": Decimal(int((evaluation_time - latest).total_seconds())) / Decimal(60),
        "duplicateRate": Decimal(counts["duplicateObservationCount"]) / Decimal(observed),
        "classificationCoverage": Decimal(counts["classifiedObservationCount"]) / Decimal(observed),
        "provenanceCoverage": Decimal(counts["provenancedObservationCount"]) / Decimal(observed),
    }
    states: dict[str, str] = {}
    for name in entry["metrics"]:
        first, second = _bounds(entry, name)
        metric = values[name]
        if name in MINIMUM_METRICS:
            states[name] = "PASS" if metric >= first else "WARN" if metric >= second else "FAIL"
        else:
            states[name] = "PASS" if metric <= first else "WARN" if metric <= second else "FAIL"
    codes = {METRIC_CODES[name][0 if state == "WARN" else 1] for name, state in states.items() if state != "PASS"}
    banking = set()
    if unresolved:
        banking.add(RECONCILIATION_CODE)
    if personal_data:
        banking.add(PERSONAL_DATA_CODE)
    if absent_member:
        banking.add(MISSING_CODE)
    status = "FAIL" if banking or "FAIL" in states.values() else "WARN" if "WARN" in states.values() else "PASS"
    detail = {name: {"state": states[name], "value": format(values[name].quantize(QUANTUM, rounding=ROUND_HALF_EVEN), "f")} for name in states}
    return {"status": status, "reasonCodes": sorted(codes | banking)}, detail


def evaluate_readiness_fixture(policy: dict[str, Any], fixture: dict[str, Any], files: dict[str, bytes]) -> dict[str, Any]:
    """Decide one pack readiness fixture (fixtures/readiness/*.json) with the evaluator's own logic and scanner."""
    _check_policy(policy, fixture["sourceClass"])
    measurements = fixture["measurements"]
    counts = {name: measurements[name] for name in measurements if name != "latestObservationTime"}
    latest = None if measurements["latestObservationTime"] is None else _time(measurements["latestObservationTime"])
    personal = False
    mutation = fixture["mutation"]
    if mutation is not None:
        if mutation["builder"] != MUTATION_BUILDER:
            raise ReadinessInputError("mutation builder is not closed")
        value = json.loads(files[mutation["member"]])
        _, index, field = mutation["field"].split(".")
        value["records"][int(index)][field] = luhn_run()
        personal = bool(personal_data_hits(json.dumps(value, sort_keys=True)))
    unresolved = sum(fixture["reconciliation"].values())
    decision, _ = decide(policy, fixture["sourceClass"], _time(fixture["evaluationTime"]), counts, latest, unresolved, personal)
    return decision


# --- entry point ----------------------------------------------------------------------------------------------------


def _follow(name: str, data: bytes, calls: int) -> None:
    """Read one pack file as the loader does, from `calls` calls deeper in the stack."""
    if calls:
        _follow(name, data, calls - 1)
    else:
        validate_static_data(load_structured(data, name), path=name)


def _load_pack(pack_root: Path) -> ValidatedPack:
    """The loader refuses every unusable pack file itself, except nesting it cannot follow; that file is named here.

    The first walk is no deeper than the loader, so it names only a file that the loader cannot follow. The second one,
    16 calls deeper, finds a file just past the limit that the first one can still follow.
    """
    try:
        return load_pack(pack_root)
    except RecursionError:
        for calls in (0, 16):
            for name, data in pack_files(pack_root).items():
                if is_structured(name):
                    with _reading(name):
                        _follow(name, data, calls)
        raise


def _pack_data(pack_root: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """The manifest, the one readiness policy and the one record-type declaration of the pack."""
    pack = _load_pack(pack_root)
    found: dict[str, list[dict[str, Any]]] = {POLICY_KIND: [], RECORD_TYPES_KIND: []}
    for resource in pack.manifest["content"]["readiness"]:
        path = resource["path"]
        if path.endswith(".json"):
            value = _json(path, _text(path, pack.files[path]))
            if isinstance(value, dict) and value.get("kind") in (POLICY_KIND, RECORD_TYPES_KIND):
                found[value["kind"]].append(value)
    if len(found[POLICY_KIND]) != 1:
        raise ReadinessInputError("the pack does not declare exactly one readiness policy")
    if len(found[RECORD_TYPES_KIND]) != 1:
        raise ReadinessInputError("the pack does not declare exactly one record-type declaration")
    if not _usable_identity(found[POLICY_KIND][0].get("version")):
        raise ReadinessInputError("readiness policy has no usable version")
    return pack.manifest, found[POLICY_KIND][0], found[RECORD_TYPES_KIND][0]


def _inventory(base: Path) -> dict[str, Any]:
    path = _safe_member(base, INVENTORY_NAME)
    if path is None:
        raise ReadinessInputError("source inventory is absent")
    with _reading(INVENTORY_NAME):
        data = _read_regular(path)
    inventory = _json(INVENTORY_NAME, _text(INVENTORY_NAME, data))
    if not isinstance(inventory, dict) or set(inventory) != INVENTORY_FIELDS:
        raise ReadinessInputError("source inventory fields are not closed")
    if (inventory["apiVersion"], inventory["kind"]) != INVENTORY_IDENTITY or not isinstance(inventory["sources"], list) or not inventory["sources"]:
        raise ReadinessInputError("source inventory identity differs")
    if not _usable_identity(inventory["id"]):
        raise ReadinessInputError("source inventory has no usable id")
    seen: set[str] = set()
    for place, source in enumerate(inventory["sources"], start=1):
        if isinstance(source, dict) and not _usable_identity(source.get("id")):
            raise ReadinessInputError(f"source {place} of the inventory has no usable id")
        if not isinstance(source, dict) or set(source) != SOURCE_FIELDS:
            raise ReadinessInputError("source fields are not closed")
        if not isinstance(source["dataPaths"], list) or not source["dataPaths"] or not isinstance(source["evidenceIds"], list):
            raise ReadinessInputError("source data paths or evidence ids are not lists")
        if not isinstance(source["classification"], str):
            raise ReadinessInputError("source classification is not a string")
        if not all(isinstance(item, str) and item.strip() for item in source["evidenceIds"]):
            raise ReadinessInputError("source evidence ids are not nonblank strings")
        if source["id"] in seen:
            raise ReadinessInputError("source ids are not unique")
        seen.add(source["id"])
    return inventory


def evaluate(pack_root: Path, input_dir: Path, evaluation_time: str) -> dict[str, Any]:
    """Return the canonical verdict for `input_dir` at the fixed instant `evaluation_time`, under the policy of `pack_root`."""
    instant = _time(evaluation_time)
    base = _checked_directory(Path(input_dir))
    manifest, policy, declaration = _pack_data(Path(pack_root))
    classes = _record_types(declaration)
    inventory = _inventory(base)
    for source in inventory["sources"]:
        _check_policy(policy, source["sourceClass"])
        if source["sourceClass"] not in classes:
            raise ReadinessInputError(f"source class has no declared record types: {source['sourceClass']}")
    members: dict[str, list[dict[str, Any]] | None] = {}
    texts: dict[str, str] = {}
    for source in inventory["sources"]:
        for relative in source["dataPaths"]:
            path = _safe_member(base, relative)
            if path is None:
                members[relative] = None
                continue
            with _reading(relative):
                data = _read_regular(path)
            members[relative], texts[relative] = _member_records(relative, _text(relative, data))
    measured = {source["id"]: _measure(source, members, classes[source["sourceClass"]], instant) for source in inventory["sources"]}
    times = [item["latest"] for item in measured.values() if item["latest"] is not None]
    if not times:
        raise ReadinessInputError("the input carries no observation time")
    snapshot = max(times)
    known: dict[str, set[str]] = {}
    for item in measured.values():
        for name, values in item["identities"].items():
            known.setdefault(name, set()).update(values)
    results = []
    for source in sorted(inventory["sources"], key=lambda item: item["id"]):
        item = measured[source["id"]]
        counts = item["counts"]
        # Only a source made of untimed records (documents) is observed as of the input snapshot.
        latest = item["latest"] if item["latest"] is not None else (snapshot if counts["observedRecordCount"] else None)
        unresolved = sum(not isinstance(value, str) or value not in known.get(name, set()) for name, value in item["references"])
        personal = any(personal_data_hits(texts[path]) for path in source["dataPaths"] if path in texts)
        decision, detail = decide(policy, source["sourceClass"], instant, counts, latest, unresolved, personal, item["absentMember"])
        results.append({
            "sourceId": source["id"],
            "sourceClass": source["sourceClass"],
            "status": decision["status"],
            "reasonCodes": decision["reasonCodes"],
            "observedRecordCount": counts["observedRecordCount"],
            "latestObservationTime": None if latest is None else latest.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "metrics": detail,
        })
    ready = all(item["status"] == "PASS" for item in results)
    return {
        "apiVersion": "harness.planeon.ai/readiness-verdict/v1alpha1",
        "kind": "ReadinessVerdict",
        "packId": manifest["metadata"]["id"],
        "packVersion": manifest["metadata"]["version"],
        "policy": {"id": policy["id"], "version": policy["version"]},
        "sourceInventoryId": inventory["id"],
        "evaluationTime": instant.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": results,
        "overallStatus": "READY" if ready else "BLOCKED",
        "evidence": dict(EVIDENCE),
    }


def verdict_bytes(verdict: dict[str, Any]) -> bytes:
    return canonical_json_bytes(verdict)
