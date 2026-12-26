"""IND-BANK-003 banking governance-integrations acceptance tests."""

from __future__ import annotations

import copy
import dataclasses
import importlib.util
import json
import shutil
from pathlib import Path

import pytest
import yaml

from planeon_industry_packs.errors import PackValidationError
from planeon_industry_packs.loader import load_pack

ROOT = Path(__file__).resolve().parents[2]
COMMON = ROOT / "common"
PACK_ROOT = ROOT / "packs/banking"


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HANDLER = _load("ind_bank_003_handler", "ci/handlers/ind_bank_003.py")
IB1 = _load("ind_bank_001_handler_for_003_tests", "ci/handlers/ind_bank_001.py")

STEMS = sorted(HANDLER.EXPECTED_VECTORS)


@pytest.fixture(scope="module")
def pack():
    return load_pack(PACK_ROOT, common_root=COMMON)


@pytest.fixture(scope="module")
def records(pack):
    return HANDLER.check_record_sets(pack)


def _vector(stem: str) -> dict:
    return json.loads((PACK_ROOT / f"fixtures/governance/{stem}.json").read_text(encoding="utf-8"))


def _with_file(pack, path: str, value) -> object:
    files = dict(pack.files)
    files[path] = json.dumps(value).encode("utf-8")
    return dataclasses.replace(pack, files=files)


def test_vector_names_equal_contract_section_5() -> None:
    assert len(STEMS) == 46
    assert sorted(path.stem for path in (PACK_ROOT / "fixtures/governance").glob("*.json")) == STEMS
    assert sum(stem.startswith("ready-") for stem in STEMS) == 7


def test_governance_form_meets_every_label() -> None:
    report, accepted = HANDLER.run_governance()
    assert accepted is True
    assert report["vectorCount"] == 46 and report["vectorsMeetingLabel"] == 46 and report["mismatches"] == []
    assert report["packVersion"] == "0.3.2"
    assert report["evidence"] == {"published": False, "runtimeEvidence": False, "assuranceEvidence": False, "tenantAcceptance": False}


@pytest.mark.parametrize("stem", STEMS)
def test_every_vector_meets_its_label(stem: str, pack, records) -> None:
    value = _vector(stem)
    assert HANDLER.evaluate_vector(stem, value, records, pack) == value["expectedDecision"]


def test_handler_refuses_other_argv() -> None:
    for argv in ([], ["white-goods"], ["readiness-evaluate"], ["readiness-evaluate", "white-goods"], ["banking", "extra"]):
        with pytest.raises(SystemExit):
            HANDLER.main(argv)


@pytest.mark.parametrize("path", [item[2] for item in HANDLER.CONTROL_TRIPLES])
def test_record_set_fields_are_closed(path: str, pack) -> None:
    value = json.loads(pack.files[path])
    value["unexpectedField"] = True
    with pytest.raises(HANDLER.Refusal, match="fields are not closed"):
        HANDLER.check_record_sets(_with_file(pack, path, value))


@pytest.mark.parametrize("field", ["dataGrants", "executionEntitlement", "businessAuthority"])
def test_record_set_refuses_grant_entitlement_or_authority_field(field: str, pack) -> None:
    path = "controls/autonomy-policy.json"
    value = json.loads(pack.files[path])
    value["actionClasses"][0][field] = []
    with pytest.raises(HANDLER.Refusal):
        HANDLER.check_record_sets(_with_file(pack, path, value))


def test_nested_record_fields_are_closed(pack) -> None:
    path = "controls/integration-declarations.json"
    value = json.loads(pack.files[path])
    value["declarations"][0]["connectionProfile"] = "synthetic"
    with pytest.raises(HANDLER.Refusal, match="fields are not closed"):
        HANDLER.check_record_sets(_with_file(pack, path, value))


def test_binding_schema_pins_name_the_three_bound_schemas() -> None:
    assert sorted(HANDLER.BINDING_SCHEMA_PINS) == ["approvalRequestSchema", "compositionCommonSchema", "lifecycleCommonSchema"]


@pytest.mark.parametrize("name", sorted(HANDLER.BINDING_SCHEMA_PINS))
@pytest.mark.parametrize("part", ["sha256", "path"])
def test_contract_binding_refuses_a_schema_reference_off_its_pin(name: str, part: str, pack) -> None:
    path = "controls/contract-binding.json"
    value = json.loads(pack.files[path])
    assert (value[name]["path"], value[name]["sha256"]) == HANDLER.BINDING_SCHEMA_PINS[name]
    if part == "sha256":
        digest = value[name]["sha256"]
        value[name]["sha256"] = ("0" if digest[0] != "0" else "1") + digest[1:]
    else:
        value[name]["path"] = value[name]["path"].replace(".schema.json", "-other.schema.json")
    with pytest.raises(HANDLER.Refusal, match="differs from its pin"):
        HANDLER.check_record_sets(_with_file(pack, path, value))


def test_fifth_undeclared_governance_questionnaire_is_refused_with_the_same_message(pack) -> None:
    manifest = copy.deepcopy(pack.manifest)
    manifest["content"]["questionnaires"].append(
        {"id": "banking.governance.undeclared", "stage": "governance-and-regulation", "path": "questions/governance/undeclared.yaml"}
    )
    with pytest.raises(ValueError, match="questionnaire outside the business stage"):
        IB1.questionnaire_contract(dataclasses.replace(pack, manifest=manifest))


def test_the_four_declared_governance_questionnaires_pass_the_business_contract(pack) -> None:
    IB1.questionnaire_contract(pack)
    assert IB1.DECLARED_GOVERNANCE_QUESTIONNAIRES == set(HANDLER.QUESTIONNAIRE_TRIPLES)


def test_invariant_rows_are_verbatim(records) -> None:
    rows = {item["id"]: item["statement"] for item in records["controls/autonomy-policy.json"]["invariants"]}
    assert rows == HANDLER.INVARIANTS


# INV01: installing the pack creates no grant; the loader's closed manifest schema refuses a grant field.
def test_inv01_loader_refuses_a_manifest_grant_field(tmp_path: Path) -> None:
    copy_root = tmp_path / "banking"
    shutil.copytree(PACK_ROOT, copy_root)
    manifest = yaml.safe_load((copy_root / "pack.yaml").read_text(encoding="utf-8"))
    manifest["metadata"]["dataGrants"] = [{"synthetic": True}]
    (copy_root / "pack.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    with pytest.raises(PackValidationError) as caught:
        load_pack(copy_root, common_root=COMMON)
    assert caught.value.as_dict()["reason"] == "MANIFEST_SCHEMA_INVALID"


# INV03: permitted action, executor, approval and derived mode agree; a summary never broadens a child.
def test_inv03_derived_mode_must_equal_declared_mode(records) -> None:
    case = copy.deepcopy(_vector("ready-a3-task-update")["scenario"]["case"])
    case["declaredMode"] = "A2"
    case["effectiveMode"] = "A2"
    case["profiles"] = []
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "AGENT_EXECUTION_ABOVE_DECLARED_MODE"
    case = copy.deepcopy(_vector("ready-a2-human-submit")["scenario"]["case"])
    case["steps"] = case["steps"][:1] + case["steps"][2:]
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "DERIVED_MODE_MISMATCH"


def test_inv03_child_mode_is_never_inherited(records) -> None:
    case = copy.deepcopy(_vector("fail-summary-broadens-child")["scenario"]["case"])
    case["children"][0]["declaredMode"] = "A3"
    HANDLER.evaluate_case(case, records)
    del case["children"][0]["declaredMode"]
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "CHILD_MODE_MISSING"


def test_inv03_agent_never_submits_or_approves_payment_at_any_mode(records) -> None:
    for action, code in (("submit", "AGENT_SUBMIT_FORBIDDEN"), ("approve_payment", "AGENT_APPROVES_PAYMENT")):
        case = copy.deepcopy(_vector("ready-a2-human-submit")["scenario"]["case"])
        case["steps"][2]["actionClass"] = action
        case["steps"][2]["executor"] = "AGENT"
        with pytest.raises(HANDLER.Decision) as caught:
            HANDLER.evaluate_case(case, records)
        assert caught.value.code == code


# INV18: a failed check drops the effective mode to the preparation scope; it never rises.
def test_inv18_failed_check_downgrades_and_disables(records) -> None:
    case = copy.deepcopy(_vector("ready-downgrade-after-failed-check")["scenario"]["case"])
    HANDLER.evaluate_case(case, records)
    case["steps"][1]["enabled"] = True
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "EXECUTION_NOT_DISABLED_AFTER_FAILED_CHECK"


@pytest.mark.parametrize("check", ["compatibility", "capability", "protectedPolicy"])
def test_inv18_every_check_kind_triggers_the_downgrade(check: str, records) -> None:
    case = copy.deepcopy(_vector("ready-a3-task-update")["scenario"]["case"])
    case["checkResults"][check] = "FAIL"
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "EXECUTION_NOT_DISABLED_AFTER_FAILED_CHECK"
    case["effectiveMode"] = "A2"
    case["steps"][1]["enabled"] = False
    HANDLER.evaluate_case(case, records)


def test_inv18_effective_mode_never_rises(records) -> None:
    case = copy.deepcopy(_vector("ready-a1-read-only")["scenario"]["case"])
    case["effectiveMode"] = "A2"
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "EFFECTIVE_MODE_INVALID"
    case = copy.deepcopy(_vector("ready-a1-read-only")["scenario"]["case"])
    case["preparationScope"] = "A2"
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "PREPARATION_SCOPE_INVALID"


def test_profiles_never_raise_a_mode(records) -> None:
    case = copy.deepcopy(_vector("ready-a3-task-update")["scenario"]["case"])
    case["profiles"] = ["IP16"]
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_case(case, records)
    assert caught.value.code == "CASE_ABOVE_PROFILE"


def test_waiver_never_satisfies_promotion(records) -> None:
    scenario = _vector("fail-active-waiver-promotion-blocked")["scenario"]
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_waiver(copy.deepcopy(scenario), records)
    assert caught.value.code == "WAIVER_DOES_NOT_SATISFY_PROMOTION"


def test_outcome_states_need_their_evidence_in_order(records) -> None:
    claims = _vector("ready-outcome-final")["scenario"]["claims"]
    HANDLER.evaluate_claims(copy.deepcopy(claims), records)
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_claims([claims[0], claims[2]], records)
    assert caught.value.code == "OUTCOME_ORDER_INVALID"


def test_governance_rule_is_a_plain_pack_rule(pack) -> None:
    rule = json.loads(pack.files["rules/governance.json"])
    assert set(rule) == {"apiVersion", "kind", "id", "stage", "when", "action"}
    assert (rule["id"], rule["stage"]) == ("banking.governance.block-unsafe-action", "governance-and-regulation")


def test_descriptor_is_the_contract_block() -> None:
    descriptor = json.loads((ROOT / "ci/targets/ind-bank-003.json").read_text(encoding="utf-8"))
    assert descriptor["packetId"] == "IND-BANK-003"
    assert [target["name"] for target in descriptor["targets"]] == ["governance-integrations", "readiness-evaluate"]
    assert all(target["acceptedVariables"] == {"PACK": {"const": "banking"}} for target in descriptor["targets"])


# INV03 per node (issue 21): a child's declared mode equals the mode derived from its own subtree.
def _case(stem: str) -> dict:
    return copy.deepcopy(_vector(stem)["scenario"]["case"])


def _code(case: dict, records) -> str | None:
    try:
        HANDLER.evaluate_case(case, records)
    except HANDLER.Decision as decision:
        return decision.code
    return None


def _child(mode: str, steps: list[dict], children: list[dict] | None = None) -> dict:
    return {"childId": "synthetic.child.test", "declaredMode": mode, "steps": copy.deepcopy(steps), "children": children or []}


def _agent(action: str) -> dict:
    return {
        "stepId": "step-test", "actionClass": action, "sideEffectCategory": "READ_ONLY", "executor": "AGENT", "enabled": True, "write": None,
    }


def _human_submit() -> dict:
    return _case("ready-a2-human-submit")["steps"][2]


@pytest.mark.parametrize(("mode", "code"), [("A1", None), ("A2", "DERIVED_MODE_MISMATCH"), ("A3", "DERIVED_MODE_MISMATCH")])
def test_inv03_read_only_child_declares_exactly_its_derived_mode(mode: str, code: str | None, records) -> None:
    case = _case("ready-a3-task-update")
    case["children"] = [_child(mode, [_agent("read_evidence")])]
    assert _code(case, records) == code


@pytest.mark.parametrize(("mode", "code"), [("A1", None), ("A2", "DERIVED_MODE_MISMATCH")])
def test_inv03_nested_child_and_sibling_are_judged_on_their_own(mode: str, code: str | None, records) -> None:
    nested = _case("ready-a3-task-update")
    nested["children"] = [_child("A1", [_agent("read_evidence")], [_child(mode, [_agent("read_evidence")])])]
    assert _code(nested, records) == code
    siblings = _case("ready-a3-task-update")
    siblings["children"] = [_child("A1", [_agent("read_evidence")]), _child(mode, [_agent("read_evidence")])]
    assert _code(siblings, records) == code


def test_inv03_child_derives_from_its_subtree_not_only_its_own_steps(records) -> None:
    grandchild = _child("A2", [_agent("prepare_action")])
    case = _case("ready-a3-task-update")
    case["children"] = [_child("A1", [_agent("read_evidence")], [grandchild])]
    assert _code(case, records) == "DERIVED_MODE_MISMATCH"
    case["children"] = [_child("A2", [_agent("read_evidence")], [grandchild])]
    assert _code(case, records) is None
    case["children"] = [grandchild]
    assert _code(case, records) is None


@pytest.mark.parametrize("mode", ["A2", "A3"])
def test_inv03_human_only_child_stays_at_or_below_its_parent(mode: str, records) -> None:
    case = _case("ready-a3-task-update")
    case["children"] = [_child(mode, [_human_submit()])]
    assert _code(case, records) is None
    case = _case("ready-a1-read-only")
    case["children"] = [_child(mode, [_human_submit()])]
    assert _code(case, records) == "DERIVED_MODE_MISMATCH"


def test_inv03_human_only_child_is_bound_by_its_immediate_parent(records) -> None:
    case = _case("ready-a3-task-update")
    case["children"] = [_child("A1", [_agent("read_evidence")], [_child("A2", [_human_submit()])])]
    assert _code(case, records) == "DERIVED_MODE_MISMATCH"


# Approval identities (issue 22): judged before maker-checker separation and quorum.
def _approval_case(**fields) -> dict:
    case = _case("ready-a3-task-update")
    case["steps"][1]["write"]["approval"].update(fields)
    return case


MAKER, FIRST, SECOND = "synthetic.actor.maker-01", "synthetic.actor.checker-01", "synthetic.actor.checker-02"


@pytest.mark.parametrize("field", ["requestId", "requesterRef"])
@pytest.mark.parametrize("value", [None, "", " ", "ab", 0, ["synthetic.actor.maker-01"], "synthetic.actor.maker-01\n"])
def test_malformed_request_or_requester_identity_blocks(field: str, value, records) -> None:
    assert _code(_approval_case(**{field: value}), records) == "APPROVAL_IDENTITY_INVALID"


@pytest.mark.parametrize(
    "value",
    [None, "ab", FIRST, {FIRST: 1, SECOND: 2}, [], [None, 0], ["", " "], [FIRST, " "], [FIRST, [SECOND]], [FIRST, {}], [FIRST, FIRST], [FIRST, SECOND, FIRST]],
)
def test_malformed_or_repeated_approvers_block(value, records) -> None:
    assert _code(_approval_case(approverRefs=value), records) == "APPROVAL_IDENTITY_INVALID"


def test_quorum_and_self_approval_are_judged_on_stable_identities(records) -> None:
    assert _code(_approval_case(), records) is None
    assert _code(_approval_case(approverRefs=[FIRST]), records) == "APPROVER_QUORUM_NOT_MET"
    assert _code(_approval_case(requiredQuorum=3), records) == "APPROVER_QUORUM_NOT_MET"
    assert _code(_approval_case(approverRefs=[MAKER, FIRST]), records) == "SELF_APPROVAL"
    assert _code(_approval_case(approverRefs=[MAKER, MAKER]), records) == "APPROVAL_IDENTITY_INVALID"


# Evaluation instant (issue 23): decisionTime <= evaluationTime < expiresAt, on a fixed instant.
@pytest.mark.parametrize(
    ("instant", "code"),
    [
        ("2026-01-15T11:59:59Z", "APPROVAL_NOT_YET_DECIDED"),
        ("2026-01-15T12:00:00Z", None),
        ("2026-01-16T11:59:59Z", None),
        ("2026-01-16T12:00:00Z", "APPROVAL_EXPIRED"),
        ("2026-01-17T12:00:00Z", "APPROVAL_EXPIRED"),
    ],
)
def test_approval_counts_only_inside_its_interval(instant: str, code: str | None, records) -> None:
    case = _case("ready-a3-task-update")
    case["evaluationTime"] = instant
    assert _code(case, records) == code


@pytest.mark.parametrize("stem", ["ready-a1-read-only", "ready-a3-task-update"])
def test_case_without_a_valid_instant_is_refused(stem: str, records) -> None:
    case = _case(stem)
    del case["evaluationTime"]
    with pytest.raises(HANDLER.Refusal, match="fields are not closed: case"):
        HANDLER.evaluate_case(case, records)
    for value in (None, "", "yesterday", "2026-02-30T12:00:00Z"):
        case["evaluationTime"] = value
        with pytest.raises(ValueError):
            HANDLER.evaluate_case(case, records)


def test_no_vector_reads_the_wall_clock(pack, records, monkeypatch: pytest.MonkeyPatch) -> None:
    class NoClock(HANDLER.datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("the wall clock was read")

        utcnow = today = now

    monkeypatch.setattr(HANDLER, "datetime", NoClock)
    assert not hasattr(HANDLER, "time")
    for stem in STEMS:
        value = _vector(stem)
        assert HANDLER.evaluate_vector(stem, value, records, pack) == value["expectedDecision"]


# Waiver evidence (issue 24): identities and scope come before the active-waiver reason; promotion always stays blocked.
def _waiver_code(records, *, assessed: str | None = None, **fields) -> str:
    scenario = copy.deepcopy(_vector("fail-active-waiver-promotion-blocked")["scenario"])
    scenario["waiver"].update(fields)
    if assessed is not None:
        scenario["assessedScopeId"] = assessed
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_waiver(scenario, records)
    return caught.value.code


@pytest.mark.parametrize("field", ["scopeId", "approvalRequestId"])
@pytest.mark.parametrize("value", [None, "", " ", "ab", 0, []])
def test_waiver_without_a_stable_scope_or_request_is_incomplete(field: str, value, records) -> None:
    assert _waiver_code(records, **{field: value}) == "WAIVER_INCOMPLETE"


def test_waiver_scope_must_match_the_assessed_scope(records) -> None:
    assert _waiver_code(records, scopeId="synthetic.case.waiver-scope-02") == "WAIVER_SCOPE_MISMATCH"
    assert _waiver_code(records, assessed="synthetic.case.waiver-scope-02") == "WAIVER_SCOPE_MISMATCH"
    assert _waiver_code(records, expiresAt="2026-01-15T12:00:00Z", scopeId=None) == "WAIVER_EXPIRED"
    assert _waiver_code(records) == "WAIVER_DOES_NOT_SATISFY_PROMOTION"


def test_waiver_scenario_names_the_assessed_scope(records) -> None:
    scenario = copy.deepcopy(_vector("fail-active-waiver-promotion-blocked")["scenario"])
    del scenario["assessedScopeId"]
    with pytest.raises(HANDLER.Refusal, match="fields are not closed: waiver scenario"):
        HANDLER.evaluate_waiver(scenario, records)
    scenario = copy.deepcopy(_vector("fail-active-waiver-promotion-blocked")["scenario"])
    del scenario["waiver"]["scopeId"]
    with pytest.raises(HANDLER.Decision) as caught:
        HANDLER.evaluate_waiver(scenario, records)
    assert caught.value.code == "WAIVER_FIELDS_NOT_CLOSED"


# People-only cases (owner, 2026-12-26): with a submission, a case that only people act in may pass at exactly A2.
def test_people_only_case_with_a_submission_passes_at_exactly_a2(records) -> None:
    def people(mode: str, steps: list[dict], children: list[dict] | None = None, profiles: list[str] | None = None) -> dict:
        case = _case("ready-a2-human-submit")
        case.update(declaredMode=mode, effectiveMode=mode, steps=copy.deepcopy(steps), children=children or [])
        if profiles is not None:
            case["profiles"] = profiles
        return case

    def submission(**approval) -> dict:
        step = _human_submit()
        step["write"]["approval"].update(approval)
        return step

    payment = _human_submit()
    payment.update(stepId="step-payment", actionClass="approve_payment")
    assert _code(people("A1", [submission()]), records) == "ACTION_NOT_ADMITTED_AT_MODE"
    assert _code(people("A2", [submission()]), records) is None
    assert _code(people("A3", [submission()]), records) == "DERIVED_MODE_MISMATCH"
    assert _code(people("A2", [submission(approverRefs=[FIRST])]), records) == "APPROVER_QUORUM_NOT_MET"
    assert _code(people("A2", [submission(approverRefs=[MAKER, FIRST])]), records) == "SELF_APPROVAL"
    assert _code(people("A2", [submission(expiresAt="2026-01-15T13:00:00Z")]), records) == "APPROVAL_EXPIRED"
    assert _code(people("A2", [], [_child("A2", [submission()])]), records) is None
    assert _code(people("A1", [], [_child("A2", [submission()])]), records) == "DERIVED_MODE_MISMATCH"
    assert _code(people("A2", [submission(), payment]), records) is None
    assert _code(people("A1", [payment], profiles=["IP18"]), records) is None
    assert _code(people("A2", [payment]), records) == "DERIVED_MODE_MISMATCH"
    by_agent = submission()
    by_agent["executor"] = "AGENT"
    assert _code(people("A2", [by_agent]), records) == "AGENT_SUBMIT_FORBIDDEN"


# Every time the handler parses is written in full; a missing leading zero is a refusal, never a decision.
def test_times_without_their_leading_zeros_are_refused(records) -> None:
    case = _case("ready-a3-task-update")
    for value in ("2026-1-15T13:04:09Z", "2026-01-5T13:04:09Z", "2026-01-15T9:04:09Z", "2026-01-15T13:4:09Z", "2026-01-15T13:04:9Z"):
        case["evaluationTime"] = value
        with pytest.raises(HANDLER.Refusal, match="full form .*: evaluationTime"):
            HANDLER.evaluate_case(case, records)
    case["evaluationTime"] = "2026-01-15T13:04:09Z"
    assert _code(case, records) is None
    for field, value in (("decisionTime", "2026-01-15T9:00:00Z"), ("expiresAt", "2026-1-16T12:00:00Z")):
        with pytest.raises(HANDLER.Refusal, match=f"full form .*: {field}"):
            HANDLER.evaluate_case(_approval_case(**{field: value}), records)
    for field, value in (("evaluationTime", "2026-01-15T12:0:00Z"), ("expiresAt", "2026-02-1T12:00:00Z")):
        scenario = copy.deepcopy(_vector("fail-active-waiver-promotion-blocked")["scenario"])
        (scenario if field == "evaluationTime" else scenario["waiver"])[field] = value
        with pytest.raises(HANDLER.Refusal, match=f"full form .*: {field}"):
            HANDLER.evaluate_waiver(scenario, records)


# A malformed assessed scope never earns the active-waiver reason; the behaviour is that of 0.3.1.
def test_waiver_beside_a_malformed_assessed_scope_never_counts_as_active(records) -> None:
    for value in (None, "", " ", "ab", 0, []):
        for same, code in ((False, "WAIVER_SCOPE_MISMATCH"), (True, "WAIVER_INCOMPLETE")):
            scenario = copy.deepcopy(_vector("fail-active-waiver-promotion-blocked")["scenario"])
            scenario["assessedScopeId"] = value
            if same:
                scenario["waiver"]["scopeId"] = value
            with pytest.raises(HANDLER.Decision) as caught:
                HANDLER.evaluate_waiver(scenario, records)
            assert caught.value.code == code, (value, same)
