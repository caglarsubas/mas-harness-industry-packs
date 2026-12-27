"""IND-BANK-003 readiness evaluator tests (`harness-pack readiness-evaluate <pack_root> --input <dir> --evaluation-time <instant>`)."""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from planeon_industry_packs import cli, readiness
from planeon_industry_packs.canonical import canonical_json_bytes
from planeon_industry_packs.loader import load_pack
from planeon_industry_packs.readiness import ReadinessInputError, evaluate, evaluate_readiness_fixture, luhn_run, personal_data_hits

ROOT = Path(__file__).resolve().parents[2]
COMMON = ROOT / "common"
PACK_ROOT = ROOT / "packs/banking"
INPUT = ROOT / "tests/fixtures/banking/evaluator/input"
EXPECTED = ROOT / "tests/fixtures/banking/evaluator/expected.json"
INSTANT = "2026-01-15T11:48:00Z"
MEMBERS = (
    "data/api/product-catalogue.json", "data/events/transactions.jsonl", "data/files/product-terms.md",
    "data/postgresql/accounts.csv", "data/postgresql/parties.csv",
)


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def tenant_input(tmp_path: Path) -> Path:
    target = tmp_path / "input"
    shutil.copytree(INPUT, target)
    return target


def test_input_files_are_byte_equal_to_their_pack_counterparts() -> None:
    assert (INPUT / "source-inventory.json").read_bytes() == (PACK_ROOT / "fixtures/sources/source-inventory.json").read_bytes()
    for member in MEMBERS:
        assert (INPUT / member).read_bytes() == (PACK_ROOT / member).read_bytes()
    assert sorted(str(path.relative_to(INPUT)) for path in INPUT.rglob("*") if path.is_file()) == sorted(["source-inventory.json", *MEMBERS])


def test_verdict_equals_expected_byte_for_byte() -> None:
    verdict = evaluate(PACK_ROOT, INPUT, INSTANT)
    assert canonical_json_bytes(verdict) == EXPECTED.read_bytes()
    assert verdict["overallStatus"] == "READY"
    assert all(source["status"] == "PASS" for source in verdict["sources"])


def test_handler_readiness_form_matches_expected() -> None:
    handler = _load("ind_bank_003_handler_for_evaluator", "ci/handlers/ind_bank_003.py")
    verdict, accepted = handler.run_readiness()
    assert accepted is True and verdict == EXPECTED.read_bytes()


def test_cli_prints_the_canonical_verdict_and_exits_zero_on_ready(capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    assert cli.main(["readiness-evaluate", str(PACK_ROOT), "--input", str(INPUT), "--evaluation-time", INSTANT]) == 0
    assert capsysbinary.readouterr().out == EXPECTED.read_bytes() + b"\n"


def test_cli_requires_input_and_evaluation_time(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["--evaluation-time", INSTANT], ["--input", str(INPUT)]):
        with pytest.raises(SystemExit) as caught:
            cli.main(["readiness-evaluate", str(PACK_ROOT), *argv])
        assert caught.value.code == 2


def test_blocked_input_exits_one(tenant_input: Path, capsysbinary: pytest.CaptureFixture[bytes]) -> None:
    (tenant_input / "data/postgresql/parties.csv").unlink()
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert verdict["overallStatus"] == "BLOCKED"
    postgresql = [source for source in verdict["sources"] if source["sourceClass"] == "postgresql"][0]
    assert postgresql["reasonCodes"] == ["DATA_RECONCILIATION_MISMATCH", "MISSING_DATA"]
    assert cli.main(["readiness-evaluate", str(PACK_ROOT), "--input", str(tenant_input), "--evaluation-time", INSTANT]) == 1


def test_personal_data_in_input_blocks(tenant_input: Path) -> None:
    path = tenant_input / "data/api/product-catalogue.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["records"][0]["productFamily"] = luhn_run()
    path.write_text(json.dumps(value), encoding="utf-8")
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    api = [source for source in verdict["sources"] if source["sourceClass"] == "api"][0]
    assert api["reasonCodes"] == ["PERSONAL_DATA_FORBIDDEN"] and verdict["overallStatus"] == "BLOCKED"


def test_fails_closed_on_a_symlink(tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    member = tenant_input / "data/postgresql/parties.csv"
    outside = tenant_input.parent / "outside.csv"
    shutil.copyfile(member, outside)
    member.unlink()
    os.symlink(outside, member)
    with pytest.raises(ReadinessInputError, match="symbolic link"):
        evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert cli.main(["readiness-evaluate", str(PACK_ROOT), "--input", str(tenant_input), "--evaluation-time", INSTANT]) == 1
    assert json.loads(capsys.readouterr().out)["errors"][0]["reason"] == "READINESS_INPUT_REFUSED"


def test_fails_closed_on_a_symlinked_input_directory(tenant_input: Path) -> None:
    link = tenant_input.parent / "linked-input"
    os.symlink(tenant_input, link)
    with pytest.raises(ReadinessInputError):
        evaluate(PACK_ROOT, link, INSTANT)


def test_fails_closed_on_a_non_regular_file(tenant_input: Path) -> None:
    member = tenant_input / "data/files/product-terms.md"
    member.unlink()
    member.mkdir()
    with pytest.raises(ReadinessInputError, match="not a regular file"):
        evaluate(PACK_ROOT, tenant_input, INSTANT)


@pytest.mark.parametrize("escape", ["../outside.csv", "data/../../outside.csv", "/data/postgresql/parties.csv"])
def test_fails_closed_on_a_path_escaping_the_input(tenant_input: Path, escape: str) -> None:
    shutil.copyfile(tenant_input / "data/postgresql/parties.csv", tenant_input.parent / "outside.csv")
    inventory_path = tenant_input / "source-inventory.json"
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    for source in inventory["sources"]:
        if source["sourceClass"] == "postgresql":
            source["dataPaths"] = ["data/postgresql/accounts.csv", escape]
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    with pytest.raises(ReadinessInputError, match="escapes"):
        evaluate(PACK_ROOT, tenant_input, INSTANT)


def test_evaluator_agrees_with_ind_bank_002_on_the_nine_readiness_fixtures() -> None:
    ib2 = _load("ind_bank_002_handler_for_evaluator", "ci/handlers/ind_bank_002.py")
    pack = load_pack(PACK_ROOT, common_root=COMMON)
    sources = ib2.check_source_inventory(json.loads(pack.files["fixtures/sources/source-inventory.json"]), pack.files["ontology/banking.ttl"].decode("utf-8"))
    policy = json.loads(pack.files["data/readiness-policy.json"])
    names = sorted(path for path in pack.files if path.startswith("fixtures/readiness/"))
    assert len(names) == 9
    for name in names:
        value = json.loads(pack.files[name])
        expected, _ = ib2.evaluate_fixture(value, sources, pack.files)
        assert evaluate_readiness_fixture(policy, value, pack.files) == expected, name
        assert expected == value["expectedDecision"], name


def test_the_evaluator_scanner_agrees_with_the_handler_scanner() -> None:
    ib2 = _load("ind_bank_002_handler_for_scanner", "ci/handlers/ind_bank_002.py")
    probe = luhn_run()
    assert personal_data_hits(f"ref {probe} end") == ib2.find_disallowed(f"ref {probe} end") == [probe]
    assert personal_data_hits("synthetic-evidence") == ib2.find_disallowed("synthetic-evidence") == []


# --- the declared input contract (issues 15 to 20 and the evaluation instant) -----------------------------------------

API, EVENTS, FILES, POSTGRESQL = "banking.source.api", "banking.source.events", "banking.source.files", "banking.source.postgresql"
CATALOGUE, TRANSACTIONS, TERMS, ACCOUNTS, PARTIES = MEMBERS


def _rows(base: Path, member: str) -> list[dict[str, Any]]:
    text = (base / member).read_text(encoding="utf-8")
    if member.endswith(".json"):
        return json.loads(text)["records"]
    if member.endswith(".jsonl"):
        return [json.loads(line) for line in text.splitlines()]
    return list(csv.DictReader(text.splitlines()))


def _write(base: Path, member: str, rows: list[dict[str, Any]]) -> None:
    path = base / member
    if member.endswith(".json"):
        path.write_text(json.dumps({"records": rows}), encoding="utf-8")
    elif member.endswith(".jsonl"):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    else:
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def _set(base: Path, source_id: str, **fields: Any) -> None:
    path = base / "source-inventory.json"
    inventory = json.loads(path.read_text(encoding="utf-8"))
    next(source for source in inventory["sources"] if source["id"] == source_id).update(fields)
    path.write_text(json.dumps(inventory), encoding="utf-8")


def _source(verdict: dict[str, Any], source_id: str) -> dict[str, Any]:
    return next(source for source in verdict["sources"] if source["sourceId"] == source_id)


def _failing(verdict: dict[str, Any]) -> dict[str, list[str]]:
    assert (verdict["overallStatus"] == "READY") == all(source["status"] == "PASS" for source in verdict["sources"])
    return {source["sourceId"]: source["reasonCodes"] for source in verdict["sources"] if source["status"] != "PASS"}


def _refused(base: Path, match: str, capsys: pytest.CaptureFixture[str], *, pack: Path = PACK_ROOT, instant: str = INSTANT) -> None:
    with pytest.raises(ReadinessInputError, match=match):
        evaluate(pack, base, instant)
    capsys.readouterr()
    assert cli.main(["readiness-evaluate", str(pack), "--input", str(base), "--evaluation-time", instant]) == 1
    assert json.loads(capsys.readouterr().out)["errors"][0]["reason"] == "READINESS_INPUT_REFUSED"


@pytest.fixture()
def tenant_pack(tmp_path: Path) -> Path:
    target = tmp_path / "pack"
    shutil.copytree(PACK_ROOT, target)
    return target


def _edit_json(path: Path, change) -> None:
    value = json.loads(path.read_text(encoding="utf-8"))
    change(value)
    path.write_text(json.dumps(value), encoding="utf-8")


# Issue 15: duplicates are counted by the declared identity.
def test_key_order_changes_nothing(tenant_input: Path) -> None:
    for member in (CATALOGUE, TRANSACTIONS, ACCOUNTS, PARTIES):
        _write(tenant_input, member, [dict(reversed(row.items())) for row in _rows(tenant_input, member)])
    _write(tenant_input, TRANSACTIONS, [{"currency": row["currency"], **row} for row in _rows(tenant_input, TRANSACTIONS)])
    assert canonical_json_bytes(evaluate(PACK_ROOT, tenant_input, INSTANT)) == EXPECTED.read_bytes()


def test_a_repeated_identity_counts_even_when_other_fields_differ(tenant_input: Path) -> None:
    rows = _rows(tenant_input, TRANSACTIONS)
    rows[4]["transactionId"] = rows[0]["transactionId"]
    _write(tenant_input, TRANSACTIONS, rows)
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert _failing(verdict) == {EVENTS: ["DUPLICATE_DATA"]}
    assert _source(verdict, EVENTS)["metrics"]["duplicateRate"] == {"state": "FAIL", "value": "0.2000"}


def test_a_repeated_identity_counts_across_the_members_of_a_source(tenant_input: Path) -> None:
    _write(tenant_input, "data/events/more.jsonl", _rows(tenant_input, TRANSACTIONS)[:1])
    _set(tenant_input, EVENTS, dataPaths=[TRANSACTIONS, "data/events/more.jsonl"])
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert _failing(verdict) == {EVENTS: ["DUPLICATE_DATA"]}
    assert _source(verdict, EVENTS)["metrics"]["duplicateRate"]["value"] == "0.1667"


@pytest.mark.parametrize("value", ["absent", None, "", " ", " txn-0001", "txn-0001\t", 7, ["txn-0001"]])
def test_a_record_without_a_usable_identity_is_refused(value: Any, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(tenant_input, TRANSACTIONS)
    rows[1]["transactionId"] = value
    if value == "absent":
        del rows[1]["transactionId"]
    _write(tenant_input, TRANSACTIONS, rows)
    _refused(tenant_input, f"no usable identity: {TRANSACTIONS}", capsys)


@pytest.mark.parametrize("value", ["absent", None, "", " ", " banking.source.events", "banking.source.events\t", 7, ["banking.source.events"], {}])
def test_a_source_without_a_usable_id_is_refused(value: Any, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def change(inventory: dict[str, Any]) -> None:
        inventory["sources"][1]["id"] = value
        if value == "absent":
            del inventory["sources"][1]["id"]

    _edit_json(tenant_input / "source-inventory.json", change)
    _refused(tenant_input, "source 2 of the inventory has no usable id", capsys)


# Issue 16: completeness counts every declared required field and every named member.
@pytest.mark.parametrize("value", ["absent", None, "", "  "])
def test_a_missing_required_value_lowers_completeness(value: Any, tenant_input: Path) -> None:
    rows = _rows(tenant_input, TRANSACTIONS)
    rows[1]["amount"] = value
    if value == "absent":
        del rows[1]["amount"]
    _write(tenant_input, TRANSACTIONS, rows)
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert _failing(verdict) == {EVENTS: ["INCOMPLETE_DATA"]}
    assert _source(verdict, EVENTS)["metrics"]["completeness"] == {"state": "FAIL", "value": "0.8000"}


def test_an_absent_named_member_blocks_whatever_the_others_hold(tenant_input: Path) -> None:
    _set(tenant_input, API, dataPaths=[CATALOGUE, "data/api/second.json"])
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert _failing(verdict) == {API: ["MISSING_DATA"]} and verdict["overallStatus"] == "BLOCKED"
    assert _source(verdict, API)["observedRecordCount"] == 5


def test_zero_row_members_are_present_and_bound_to_nothing(tenant_input: Path) -> None:
    header = (tenant_input / PARTIES).read_text(encoding="utf-8").splitlines()[0]
    (tenant_input / PARTIES).write_text(header + "\n", encoding="utf-8")
    _write(tenant_input, "data/api/empty.json", [])
    _set(tenant_input, API, dataPaths=[CATALOGUE, "data/api/empty.json"])
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert _failing(verdict) == {POSTGRESQL: ["DATA_RECONCILIATION_MISMATCH"]}
    assert _source(verdict, POSTGRESQL)["observedRecordCount"] == 4
    (tenant_input / TRANSACTIONS).write_text("", encoding="utf-8")
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert _failing(verdict)[EVENTS] == ["MISSING_DATA"] and _source(verdict, EVENTS)["latestObservationTime"] is None


@pytest.mark.parametrize("extra", [{"note": "synthetic"}, {"observed_at": "2026-01-15T11:00:00Z"}])
def test_a_member_binds_by_its_keys_or_is_refused(extra: dict[str, str], tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(tenant_input, TRANSACTIONS)
    rows[3].update(extra)
    _write(tenant_input, TRANSACTIONS, rows)
    _refused(tenant_input, f"binds to 0 declared record types: {TRANSACTIONS}", capsys)


def test_a_member_that_two_record_types_cover_is_refused(tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tenant_input, PARTIES, [{"observed_at": row["observed_at"]} for row in _rows(tenant_input, PARTIES)])
    _refused(tenant_input, f"binds to 2 declared record types: {PARTIES}", capsys)


# Issue 17: credit only for usable labels and evidence identifiers.
def test_a_blank_label_or_no_evidence_earns_no_credit(tenant_input: Path) -> None:
    _set(tenant_input, API, classification=" \t")
    _set(tenant_input, EVENTS, evidenceIds=[])
    assert _failing(evaluate(PACK_ROOT, tenant_input, INSTANT)) == {API: ["UNCLASSIFIED_DATA"], EVENTS: ["UNPROVENANCED_DATA"]}


@pytest.mark.parametrize(
    ("fields", "match"),
    [
        *(({"evidenceIds": value}, "evidence ids") for value in ([None], [""], [" "], [7], ["banking.evidence.api-inspection", None], None)),
        *(({"classification": value}, "classification") for value in (None, 7, ["internal-synthetic"])),
    ],
)
def test_an_unusable_label_or_evidence_entry_is_refused(fields: dict[str, Any], match: str, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _set(tenant_input, API, **fields)
    _refused(tenant_input, match, capsys)


# Issue 18: every declared instant is read, checked and never borrowed.
@pytest.mark.parametrize("value", ["absent", None, "", "yesterday", "2026-01-15", "2026-1-15T11:32:00Z", "2026-02-30T11:32:00Z", "2026-01-15T11:32:60Z", 7])
@pytest.mark.parametrize(("member", "field"), [(CATALOGUE, "observedAt"), (TRANSACTIONS, "bookingTime"), (TRANSACTIONS, "valueTime"), (PARTIES, "observed_at")])
def test_an_unusable_instant_is_refused(member: str, field: str, value: Any, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(tenant_input, member)
    if value == "absent" and member.endswith(".csv"):
        rows = [{key: item for key, item in row.items() if key != field} for row in rows]
    elif value == "absent":
        del rows[0][field]
    else:
        rows[0][field] = value
    _write(tenant_input, member, rows)
    _refused(tenant_input, f"{field} in {member}", capsys)


def test_a_time_in_an_undeclared_field_is_refused(tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(tenant_input, ACCOUNTS)
    rows[2]["opened_date"] = "2025-09-01T00:00:00Z"
    _write(tenant_input, ACCOUNTS, rows)
    _refused(tenant_input, f"not declared as an instant holds a time: opened_date in {ACCOUNTS}", capsys)


def test_only_untimed_sources_use_the_snapshot(tenant_input: Path) -> None:
    rows = _rows(tenant_input, CATALOGUE)
    _write(tenant_input, CATALOGUE, [{**row, "observedAt": "2026-01-15T03:00:00Z"} for row in rows])
    verdict = evaluate(PACK_ROOT, tenant_input, INSTANT)
    assert _failing(verdict) == {API: ["STALE_DATA"]}
    assert _source(verdict, API)["latestObservationTime"] == "2026-01-15T03:00:00Z"
    assert _source(verdict, FILES)["latestObservationTime"] == INSTANT


def test_an_input_without_any_observation_time_is_refused(tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_json(tenant_input / "source-inventory.json", lambda value: value.update(sources=[item for item in value["sources"] if item["id"] == FILES]))
    _refused(tenant_input, "no observation time", capsys)


# Issue 19: unresolved references are the judged source's own.
def _second_events_source(base: Path, rows: list[dict[str, Any]]) -> str:
    _write(base, "data/events/second.jsonl", rows)

    def add(value: dict[str, Any]) -> None:
        events = next(item for item in value["sources"] if item["id"] == EVENTS)
        value["sources"].append({**events, "id": "banking.source.events-second", "dataPaths": ["data/events/second.jsonl"]})

    _edit_json(base / "source-inventory.json", add)
    return "banking.source.events-second"


def test_only_the_source_with_the_unresolved_reference_fails(tenant_input: Path) -> None:
    rows = [{**row, "transactionId": f"{row['transactionId']}-b"} for row in _rows(tenant_input, TRANSACTIONS)]
    second = _second_events_source(tenant_input, rows)
    assert evaluate(PACK_ROOT, tenant_input, INSTANT)["overallStatus"] == "READY"
    rows[0]["accountId"] = "acct-9999"
    _write(tenant_input, "data/events/second.jsonl", rows)
    assert _failing(evaluate(PACK_ROOT, tenant_input, INSTANT)) == {second: ["DATA_RECONCILIATION_MISMATCH"]}


def test_references_resolve_against_every_member(tenant_input: Path) -> None:
    rows = _rows(tenant_input, ACCOUNTS)
    _write(tenant_input, ACCOUNTS, rows[:2])
    _write(tenant_input, "data/postgresql/accounts-more.csv", rows[2:])
    _set(tenant_input, POSTGRESQL, dataPaths=[ACCOUNTS, "data/postgresql/accounts-more.csv", PARTIES])
    assert canonical_json_bytes(evaluate(PACK_ROOT, tenant_input, INSTANT)) == EXPECTED.read_bytes()


@pytest.mark.parametrize("value", [None, "", " ", 7, ["acct-0001"], "acct-0001 "])
def test_an_unusable_reference_counts_as_unresolved(value: Any, tenant_input: Path) -> None:
    rows = _rows(tenant_input, TRANSACTIONS)
    rows[4]["accountId"] = value
    _write(tenant_input, TRANSACTIONS, rows)
    assert "DATA_RECONCILIATION_MISMATCH" in _failing(evaluate(PACK_ROOT, tenant_input, INSTANT))[EVENTS]


def test_every_row_is_checked_when_the_first_lacks_the_reference(tenant_input: Path) -> None:
    rows = _rows(tenant_input, TRANSACTIONS)
    del rows[0]["accountId"]
    rows[3]["accountId"] = "acct-9999"
    _write(tenant_input, TRANSACTIONS, rows)
    assert _failing(evaluate(PACK_ROOT, tenant_input, INSTANT)) == {EVENTS: ["DATA_RECONCILIATION_MISMATCH", "INCOMPLETE_DATA"]}


# Issue 20: the policy is validated before any verdict.
def _metrics(value: dict[str, Any]) -> dict[str, Any]:
    return value["sourceClasses"]["events"]["metrics"]


@pytest.mark.parametrize(
    "change",
    [
        lambda metrics: metrics.pop("duplicateRate"),
        lambda metrics: metrics.update(extra={"passMinimum": "1", "warnMinimum": "1"}),
        lambda metrics: metrics.update(completeness=None),
        lambda metrics: metrics["completeness"].pop("passMinimum"),
        lambda metrics: metrics["completeness"].update(passMaximum="1"),
        *(lambda metrics, value=value: metrics["freshnessMinutes"].update(warnMaximum=value)
          for value in ("Infinity", "NaN", "-1", "+15", "1e3", "", " 15", ".5", "15.", "\u0661\u0665", 15, None)),
        lambda metrics: metrics["freshnessMinutes"].update(passMaximum="16"),
        lambda metrics: metrics["completeness"].update(warnMinimum="0.995"),
        lambda metrics: metrics["completeness"].update(passMinimum="1.01"),
        lambda metrics: metrics["duplicateRate"].update(warnMaximum="1.5"),
    ],
)
def test_an_unusable_policy_is_refused(change, tenant_pack: Path, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_json(tenant_pack / "data/readiness-policy.json", lambda value: change(_metrics(value)))
    _refused(tenant_input, "readiness policy", capsys, pack=tenant_pack)
    policy = json.loads((tenant_pack / "data/readiness-policy.json").read_text(encoding="utf-8"))
    fixtures = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((PACK_ROOT / "fixtures/readiness").glob("*.json"))]
    judged = [value for value in fixtures if value["sourceClass"] == "events"]
    assert judged
    for value in judged:
        with pytest.raises(ReadinessInputError, match="readiness policy"):
            evaluate_readiness_fixture(policy, value, {})


def test_a_source_class_outside_the_policy_is_refused(tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for value in ("queue", None, ["events"]):
        _set(tenant_input, EVENTS, sourceClass=value)
        _refused(tenant_input, "source class is not in the readiness policy", capsys)


def test_a_complete_replacement_policy_is_applied(tenant_pack: Path) -> None:
    _edit_json(tenant_pack / "data/readiness-policy.json",
               lambda value: value["sourceClasses"]["api"]["metrics"].update(freshnessMinutes={"passMaximum": "10", "warnMaximum": "13.5"}))
    assert _failing(evaluate(tenant_pack, INPUT, INSTANT)) == {API: ["STALE_DATA"]}


# The record-type declaration itself.
def test_the_declared_record_types_equal_the_shapes_of_ind_bank_002() -> None:
    ib2 = _load("ind_bank_002_handler_for_record_types", "ci/handlers/ind_bank_002.py")
    declared = json.loads((PACK_ROOT / "data/record-types.json").read_text(encoding="utf-8"))["sourceClasses"]
    shapes = {item["recordType"]: tuple(item["fields"]) for items in declared.values() for item in items}
    assert shapes == {
        "product-rate": ib2.API_FIELDS, "transaction": ib2.EVENT_FIELDS, "document": ("document", "text"),
        "account": ib2.CSV_HEADERS[ACCOUNTS], "party": ib2.CSV_HEADERS[PARTIES],
    }
    assert sorted(declared) == sorted(ib2.SOURCE_CLASSES)
    assert all(item["requiredFields"] == item["fields"] for items in declared.values() for item in items)


@pytest.mark.parametrize(
    "change",
    [
        lambda value: value.pop("synthetic"),
        lambda value: value.update(sourceClasses=[]),
        lambda value: value["sourceClasses"].update(events={}),
        lambda value: value["sourceClasses"].pop("events"),
        lambda value: value["sourceClasses"]["events"].append("transaction"),
        lambda value: value["sourceClasses"]["api"].append(value["sourceClasses"]["events"][0]),
        *(lambda value, key=key, item=item: value["sourceClasses"]["events"][0].update({key: item}) for key, item in (
            ("recordType", " "), ("recordType", None), ("extra", 1), ("fields", "transactionId"), ("fields", [None]),
            ("identityField", "eventId"), ("identityField", None), ("requiredFields", ["eventId"]), ("requiredFields", None),
            ("instantFields", ["postedAt"]), ("observationTimeField", "postedAt"), ("observationTimeField", "amount"),
            ("observationTimeField", None),
            ("references", None), ("references", ["accountId"]),
            ("references", [{"field": "holder", "recordType": "account", "identityField": "account_id"}]),
            ("references", [{"field": "accountId", "recordType": "ledger", "identityField": "account_id"}]),
            ("references", [{"field": "accountId", "recordType": ["account"], "identityField": "account_id"}]),
            ("references", [{"field": "accountId", "recordType": "account", "identityField": "status"}]),
        )),
    ],
)
def test_an_unusable_declaration_is_refused(change, tenant_pack: Path, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_json(tenant_pack / "data/record-types.json", change)
    _refused(tenant_input, "record type|record-type", capsys, pack=tenant_pack)


def test_a_pack_without_the_declaration_is_refused(tenant_pack: Path, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_json(tenant_pack / "data/record-types.json", lambda value: value.update(kind="SomethingElse"))
    _refused(tenant_input, "exactly one record-type declaration", capsys, pack=tenant_pack)


# The evaluation instant: given by the caller, echoed, never derived and never the wall clock.
def test_freshness_reads_the_given_instant() -> None:
    later = evaluate(PACK_ROOT, INPUT, "2026-01-15T12:48:00Z")
    assert later["evaluationTime"] == "2026-01-15T12:48:00Z"
    assert {item["sourceId"]: item["metrics"]["freshnessMinutes"]["value"] for item in later["sources"]} == {
        API: "74.0000", EVENTS: "60.0000", FILES: "60.0000", POSTGRESQL: "85.0000",
    }
    assert _failing(later) == {API: ["FRESHNESS_NEEDS_INPUT"], EVENTS: ["STALE_DATA"]}


@pytest.mark.parametrize("value", ["", "now", "2026-01-15", "2026-1-15T11:48:00Z", "2026-02-30T11:48:00Z", "2026-01-15T11:48:00+00:00", "2026-01-15T11:48:00Z\n"])
def test_a_bad_evaluation_time_is_refused(value: str, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _refused(tenant_input, "time is not", capsys, instant=value)


def test_a_time_after_the_instant_is_refused(tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _refused(tenant_input, f"after the evaluation instant: bookingTime in {TRANSACTIONS}", capsys, instant="2026-01-15T11:47:59Z")
    rows = _rows(tenant_input, TRANSACTIONS)
    rows[0]["valueTime"] = "2026-01-16T00:00:00Z"
    _write(tenant_input, TRANSACTIONS, rows)
    _refused(tenant_input, f"after the evaluation instant: valueTime in {TRANSACTIONS}", capsys)


def test_the_evaluator_never_reads_the_wall_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoClock(readiness.datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("the wall clock was read")

        utcnow = today = now

    monkeypatch.setattr(readiness, "datetime", NoClock)
    assert not hasattr(readiness, "time")
    assert canonical_json_bytes(evaluate(PACK_ROOT, INPUT, INSTANT)) == EXPECTED.read_bytes()


# Input that cannot be read, decoded or parsed: one refusal that names the file or member, never a traceback.
POLICY, DECLARATION, INVENTORY = "data/readiness-policy.json", "data/record-types.json", "source-inventory.json"
LONG_NUMBER, DEEP, SURROGATE = "1" * 5000, 100_000, '"\\ud800"'


def _refused_by_cli(base: Path, message: str, capsys: pytest.CaptureFixture[str], *, pack: Path = PACK_ROOT) -> None:
    capsys.readouterr()
    assert cli.main(["readiness-evaluate", str(pack), "--input", str(base), "--evaluation-time", INSTANT]) == 1
    output = capsys.readouterr().out
    assert json.loads(output)["errors"] == [{"reason": "READINESS_INPUT_REFUSED", "message": message}]


def _unreadable(name: str) -> str:
    return f"input cannot be read, decoded or parsed: {name}"


@pytest.mark.parametrize("value", ["absent", None, "", " ", "0.2.0 ", 7, ["0.2.0"]])
def test_a_policy_without_a_usable_version_is_refused(value: Any, tenant_pack: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def change(policy: dict[str, Any]) -> None:
        policy["version"] = value
        if value == "absent":
            del policy["version"]

    _edit_json(tenant_pack / POLICY, change)
    _refused_by_cli(INPUT, "readiness policy has no usable version", capsys, pack=tenant_pack)


@pytest.mark.parametrize("value", [None, "", " ", " banking.inventory", 7, ["banking.inventory"], {}])
def test_an_inventory_without_a_usable_id_is_refused(value: Any, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_json(tenant_input / INVENTORY, lambda inventory: inventory.update(id=value))
    _refused_by_cli(tenant_input, "source inventory has no usable id", capsys)


@pytest.mark.parametrize("change", [
    lambda inventory: inventory.update(id="\ud800"),
    lambda inventory: inventory["sources"][0].update(id="\ud800"),
    lambda inventory: inventory["sources"][0].update(dataPaths=["\ud800"]),
    lambda inventory: inventory["sources"][0].update(description="\ud800"),
])
def test_a_lone_surrogate_in_the_inventory_is_refused_where_it_is_read(change, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_json(tenant_input / INVENTORY, change)
    _refused_by_cli(tenant_input, _unreadable(INVENTORY), capsys)


def test_a_lone_surrogate_in_the_policy_or_a_member_is_refused(tenant_pack: Path, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(tenant_input, TRANSACTIONS)
    rows[2]["currency"] = "\ud800"
    _write(tenant_input, TRANSACTIONS, rows)
    _refused_by_cli(tenant_input, _unreadable(TRANSACTIONS), capsys)
    _edit_json(tenant_pack / POLICY, lambda policy: policy.update(version="\ud800"))
    _refused_by_cli(INPUT, _unreadable(POLICY), capsys, pack=tenant_pack)


@pytest.mark.parametrize("name", ["data/a\0.json", "a" * 300 + ".json"])
def test_a_path_that_the_system_refuses_is_refused(name: str, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _set(tenant_input, API, dataPaths=[name])
    _refused_by_cli(tenant_input, _unreadable(name), capsys)


def test_a_file_that_cannot_be_opened_is_refused(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    opened = readiness._read_regular

    def deny(path: Path) -> bytes:
        if path.name == Path(ACCOUNTS).name:
            raise PermissionError(13, "Permission denied")
        return opened(path)

    monkeypatch.setattr(readiness, "_read_regular", deny)
    _refused_by_cli(INPUT, _unreadable(ACCOUNTS), capsys)


@pytest.mark.parametrize("member", [INVENTORY, CATALOGUE, TRANSACTIONS])
@pytest.mark.parametrize("content", [b"{", b"\xff", b'{"a": ' + LONG_NUMBER.encode() + b"}", b"[" * DEEP, b'{"a": ' + SURROGATE.encode() + b"}"])
def test_content_that_does_not_parse_is_refused_and_not_echoed(member: str, content: bytes, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tenant_input / member).write_bytes(content)
    _refused_by_cli(tenant_input, _unreadable(member), capsys)


def test_a_table_that_does_not_parse_is_refused(tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tenant_input / PARTIES).write_text("party_id\n" + "x" * (csv.field_size_limit() + 1) + "\n", encoding="utf-8")
    _refused_by_cli(tenant_input, _unreadable(PARTIES), capsys)


@pytest.mark.parametrize("relative", [POLICY, DECLARATION])
@pytest.mark.parametrize("depth", [3_000, DEEP])
def test_a_pack_file_nested_too_deeply_is_refused(relative: str, depth: int, tenant_pack: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = (tenant_pack / relative).read_text(encoding="utf-8")
    (tenant_pack / relative).write_text('{"deep": ' + "[" * depth + "]" * depth + ", " + text.lstrip()[1:], encoding="utf-8")
    _refused_by_cli(INPUT, _unreadable(relative), capsys, pack=tenant_pack)


@pytest.mark.parametrize(("relative", "head", "tail"), [
    (POLICY, '{"deep": ', ', "x": 1, '), (DECLARATION, '{"deep": ', ', "x": 1, '), ("questions/business/acceptance.yaml", "deep: ", "\n"),
])
def test_every_depth_around_the_loaders_limit_gives_a_verdict_or_names_the_file(relative: str, head: str, tail: str, tenant_pack: Path) -> None:
    path = tenant_pack / relative
    text = path.read_text(encoding="utf-8")
    body = text.lstrip()[1:] if relative.endswith(".json") else text

    def outcome(depth: int) -> str:
        path.write_text(head + "[" * depth + "]" * depth + tail + body, encoding="utf-8")
        try:
            return evaluate(tenant_pack, INPUT, INSTANT)["overallStatus"]
        except ValueError as exc:  # a refusal of the evaluator or of the loader; a RecursionError is neither and fails the test
            return str(exc)

    first = outcome(1)
    assert _unreadable(relative) not in first
    good, bad = 1, 3_000
    assert outcome(bad) == _unreadable(relative)
    while bad - good > 1:
        middle = (good + bad) // 2
        good, bad = (good, middle) if outcome(middle) == _unreadable(relative) else (middle, bad)
    assert [outcome(depth) for depth in range(bad - 24, bad)] == [first] * 24
    assert [outcome(depth) for depth in range(bad, bad + 24)] == [_unreadable(relative)] * 24


@pytest.mark.parametrize(("near", "beyond"), [(POLICY, DECLARATION), (DECLARATION, POLICY), (POLICY, "questions/business/acceptance.yaml")])
def test_of_two_nested_pack_files_only_the_one_the_loader_cannot_follow_is_named(near: str, beyond: str, tenant_pack: Path) -> None:
    text = {name: (tenant_pack / name).read_text(encoding="utf-8") for name in (near, beyond)}

    def outcome(name: str, depth: int) -> str:
        nested = "[" * depth + "]" * depth
        body = f'{{"deep": {nested}, "x": 1, ' + text[name].lstrip()[1:] if name.endswith(".json") else f"deep: {nested}\n" + text[name]
        (tenant_pack / name).write_text(body, encoding="utf-8")
        try:
            return evaluate(tenant_pack, INPUT, INSTANT)["overallStatus"]
        except ValueError as exc:
            return str(exc)

    good, bad = 1, 3_000
    while bad - good > 1:
        middle = (good + bad) // 2
        good, bad = (good, middle) if outcome(near, middle) == _unreadable(near) else (middle, bad)
    assert _unreadable(near) not in outcome(near, good)
    assert outcome(beyond, 3_000) == _unreadable(beyond)
    assert [outcome(near, depth) for depth in range(bad - 24, bad)] == [_unreadable(beyond)] * 24


# Tenant input follows the reading rules of the pack's own files, and the personal-data scan reads what the text decodes to.
def _escaped(value: str) -> str:
    return "".join(f"\\u{ord(character):04x}" for character in value)


@pytest.mark.parametrize(("member", "source_id"), [(CATALOGUE, API), (TRANSACTIONS, EVENTS)])
def test_the_personal_data_scan_reads_decoded_values(member: str, source_id: str, tenant_input: Path) -> None:
    field = "productFamily" if member == CATALOGUE else "currency"
    value = _rows(tenant_input, member)[0][field]
    text = (tenant_input / member).read_text(encoding="utf-8")
    for replacement, failing in ((value, {}), (luhn_run(), {source_id: ["PERSONAL_DATA_FORBIDDEN"]})):
        changed = text.replace(json.dumps(value), f'"{_escaped(replacement)}"', 1)
        assert changed != text and replacement not in changed.splitlines()[0]
        (tenant_input / member).write_text(changed, encoding="utf-8")
        assert _failing(evaluate(PACK_ROOT, tenant_input, INSTANT)) == failing


def _with_text(base: Path, member: str, addition: str) -> str:
    """Write `addition` into the first value of a table's `segment` or at the end of the terms; return the source's id."""
    if member == PARTIES:
        rows = _rows(base, PARTIES)
        rows[0]["segment"] += addition
        _write(base, PARTIES, rows)
        return POSTGRESQL
    content = (base / TERMS).read_text(encoding="utf-8")
    (base / TERMS).unlink()
    (base / member).write_text(f"{content}\n{addition}\n", encoding="utf-8")
    _set(base, FILES, dataPaths=[member])
    return FILES


TEXT_MEMBERS = [TERMS, "data/files/product-terms.txt", PARTIES]


@pytest.mark.parametrize("member", TEXT_MEMBERS)
def test_the_personal_data_scan_reads_a_text_or_a_table_as_it_is_written(member: str, tenant_input: Path) -> None:
    source_id = _with_text(tenant_input, member, " harmless")
    assert _failing(evaluate(PACK_ROOT, tenant_input, INSTANT)) == {}
    text = (tenant_input / member).read_text(encoding="utf-8")
    (tenant_input / member).write_text(text.replace(" harmless", f" {luhn_run()}", 1), encoding="utf-8")
    assert _failing(evaluate(PACK_ROOT, tenant_input, INSTANT)) == {source_id: ["PERSONAL_DATA_FORBIDDEN"]}


@pytest.mark.parametrize("member", TEXT_MEMBERS)
def test_a_null_byte_in_a_text_or_a_table_is_refused(member: str, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _with_text(tenant_input, member, "\0")
    _refused_by_cli(tenant_input, _unreadable(member), capsys)


@pytest.mark.parametrize("beside", ['"note": "%s"', '"%s": "note"', '"note": [{"deeper": ["%s"]}]'])
def test_the_personal_data_scan_reads_the_members_beside_the_records(beside: str, tenant_input: Path) -> None:
    text = (tenant_input / CATALOGUE).read_text(encoding="utf-8").lstrip()
    (tenant_input / CATALOGUE).write_text("{" + beside % _escaped(luhn_run()) + ", " + text[1:], encoding="utf-8")
    assert _failing(evaluate(PACK_ROOT, tenant_input, INSTANT)) == {API: ["PERSONAL_DATA_FORBIDDEN"]}


@pytest.mark.parametrize("member", [INVENTORY, CATALOGUE, TRANSACTIONS])
@pytest.mark.parametrize("beside", ['"twice": 1, "twice": 1', '"number": NaN', '"number": Infinity', '"number": -Infinity', '"number": 1e999'])
def test_a_doubled_key_or_a_number_that_is_not_finite_is_refused(member: str, beside: str, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = (tenant_input / member).read_text(encoding="utf-8").lstrip()
    (tenant_input / member).write_text("{" + beside + ", " + text[1:], encoding="utf-8")
    _refused_by_cli(tenant_input, _unreadable(member), capsys)


@pytest.mark.parametrize("rows", [True, False])
def test_a_doubled_column_is_refused(rows: bool, tenant_input: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lines = (tenant_input / PARTIES).read_text(encoding="utf-8").splitlines()
    lines = [f"{line},{line.split(',')[0]}" for line in (lines if rows else lines[:1])]
    (tenant_input / PARTIES).write_text("\n".join(lines) + "\n", encoding="utf-8")
    _refused_by_cli(tenant_input, _unreadable(PARTIES), capsys)


def test_a_recursion_error_that_no_pack_file_explains_is_raised_again(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: Path) -> None:
        raise RecursionError("a fault of the loader")

    monkeypatch.setattr(readiness, "load_pack", broken)
    with pytest.raises(RecursionError, match="a fault of the loader"):
        evaluate(PACK_ROOT, INPUT, INSTANT)


@pytest.mark.parametrize("fault", [ValueError, RecursionError, KeyError, OSError])
def test_a_fault_of_the_evaluator_itself_is_not_called_bad_input(fault: type[Exception], monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> None:
        raise fault("a fault of our own")

    for name in ("_measure", "_load_pack"):
        with monkeypatch.context() as patch:
            patch.setattr(readiness, name, broken)
            with pytest.raises(fault, match="a fault of our own") as caught:
                evaluate(PACK_ROOT, INPUT, INSTANT)
            assert not isinstance(caught.value, ReadinessInputError)
