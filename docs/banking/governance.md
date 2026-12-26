# Banking governance and integrations

Banking 0.3.0 adds a deterministic, data-only governance-and-integration slice to `banking.financial-services`. It
states who may do what at which autonomy, which control objectives a case must evidence, which outcome state counts as
done, which synthetic integration profiles a tenant may declare, and which regulatory themes a tenant role must rule
on. It executes no connector, issues no approval, decides no legal applicability and authorizes no production
promotion. Every record is pack-local data checked by `ci/handlers/ind_bank_003.py`.

## What the pack adds

| Resource | Path | Stage |
|----------|------|-------|
| Contract binding (ApprovalRequest v1alpha1 and its two common dependencies, by exact sha256) | `controls/contract-binding.json` | governance-and-regulation |
| Control requirements CAP01-13 with a closed control class | `controls/control-requirements.json` | governance-and-regulation |
| Integration declarations IP16, IP17, IP18 | `controls/integration-declarations.json` | integration-readiness |
| Waiver policy | `controls/waiver-policy.json` | governance-and-regulation |
| Autonomy policy (modes, action classes, invariant rows) | `controls/autonomy-policy.json` | governance-and-regulation |
| Outcome states and their negative rules | `controls/outcome-states.json` | governance-and-regulation |
| Deployer-duty evidence map (candidates only) | `controls/ai-act-deployer-map.json` | governance-and-regulation |
| Four questionnaires | `questions/governance/*.yaml`, `questions/integrations/declarations.yaml` | as declared |
| Governance rule `banking.governance.block-unsafe-action` | `rules/governance.json` | governance-and-regulation |
| 29 labelled vectors (46 since 0.3.1) | `fixtures/governance/*.json` | governance-and-regulation |

`ControlRequirement` and `IntegrationDeclaration` are not available in the bound contracts release, so both stay
`NOT_AVAILABLE_IN_BOUND_RELEASE` and the pack keeps them as pack-local record sets. No schema bytes are copied.

## Autonomy

Each case declares a mode: A1 evidence, A2 prepared action, A3 bounded execution. Every step names an action class,
its executor and its approval.

Write every time in a case or a waiver in full, as YYYY-MM-DDTHH:MM:SSZ with all leading zeros (2026-01-05T09:00:00Z);
any other form is refused.

| Action class | Side-effect category | Agent may execute at | Executor when not the agent | Approval and receipt |
|--------------|----------------------|----------------------|-----------------------------|----------------------|
| read_evidence | READ_ONLY | A1, A2, A3 | - | none; source receipt |
| prepare_action | READ_ONLY | A2, A3 | - | none; the draft has no external effect |
| submit | IRREVERSIBLE_WRITE | never | human role (A2 and A3 cases) | approved MUTATION request, maker and checker distinct; receipt |
| task_update | REVERSIBLE_WRITE | A3 only | - | the write rules; scope is the case's own task |
| approve_payment | IRREVERSIBLE_WRITE | never | human role, any mode | approved MUTATION request, distinct approver quorum |

The derived mode is the least mode whose agent set covers every agent-executed step. In a case with no agent-executed
step anywhere, the derived mode of the case is the least mode whose human set covers every human step; a child without
an agent step still has none and may not exceed its parent. The derived mode must equal the declared mode, and it is
judged on the declarations before any check result. Every child declares its own mode; a missing child mode blocks and
is never inherited, and a summary mode never broadens a child. Profiles never raise a mode: a profile above the case and
a case above a profile are both refused. Unknown action classes and unknown side effects always block.

The three invariant rows the pack enforces on its own side, quoted from the register:

- INV01: "Installing a pack MUST NOT create data grants, execution rights or business authority." The closed manifest
  schema refuses any unknown manifest field at load; the 003 handler refuses any field outside each record set's closed
  field set, including any grant, entitlement or authority field. The platform's own grant path is outside the pack.
- INV03: "The permitted action, executor, approval and derived mode MUST agree; a summary mode MUST NOT broaden child
  actions."
- INV18: "A failed compatibility, capability or protected-policy check MUST disable affected execution; fallback MUST
  use a separately defined preparation scope." After a failed check the effective mode drops to the case's preparation
  scope (A1 or A2) and every step above it is disabled. The effective mode only goes down.

## Control objectives, profiles, outcomes and waivers

- CAP01-13 each carry a control class: AUTOMATED, MANUAL or TECHNOLOGY_DEPENDENT, an owner role and the evidence kinds
  a tenant must supply.
- IP16 payments (maximum mode A2), IP17 reconciliation (A3) and IP18 reporting (A1) are synthetic declarations. They
  hold no endpoint, connection, credential value or executable configuration, only the
  `accessCredentialReferenceRequired` form; counterparties are synthetic labels.
- Outcome states are accepted, committed and final, each with its required evidence kind and in that order. A
  submission receipt is not acceptance, an upload receipt is not acceptance, and a readiness flag is not disbursement.
- A waiver documents an exception and never satisfies promotion (`WAIVER_DOES_NOT_SATISFY_PROMOTION`); an expired waiver
  or one without a compensating control is refused before that.

## Regulatory applicability (candidates)

The applicability questionnaire lists candidate themes for a tenant-authorized role to rule on per jurisdiction. The
pack asserts none of them, and its prompts are not legal advice.

## Deployer-duty evidence map (HG-D1)

`controls/ai-act-deployer-map.json` maps candidate deployer duties to a pack evidence slot or names the gap the pack
cannot fill. Every entry is marked CANDIDATE, article references are candidates for the tenant to confirm, and no legal
text is quoted. The creditworthiness of natural persons is listed as a candidate high-risk use; whether it applies is
the tenant role's ruling.

| Candidate duty id | Candidate reference | Pack evidence slot | Named gap (tenant-side evidence) |
|-------------------|---------------------|--------------------|----------------------------------|
| deployer-duty.use-per-instructions | Article 26(1), candidate | none | yes |
| deployer-duty.human-oversight | Article 26(2), candidate | `banking.control.cap02-accountable-operator` | yes |
| deployer-duty.input-data-relevance | Article 26(4), candidate | `banking.data.readiness-policy` | none |
| deployer-duty.monitoring-and-notification | Article 26(5), candidate | none | yes |
| deployer-duty.log-retention | Article 26(6), candidate | `banking.control.cap07-durable-receipt` | yes |
| deployer-duty.worker-information | Article 26(7), candidate | none | yes |
| deployer-duty.affected-person-information | Article 26(11), candidate | none | yes |
| deployer-duty.fundamental-rights-impact-assessment | Article 27, candidate | `creditworthiness-use-in-scope` | yes |
| deployer-duty.explanation-of-decisions | Article 86, candidate | none | yes |
| deployer-duty.ai-literacy | Article 4, candidate | none | yes |

The map's own `namedGap` text says what each gap is. The pack closes no named gap: where a row names a pack evidence
slot, the slot is the pack's contribution, and every gap marked "yes" stays tenant-side evidence.

## What 0.3.1 changes

Banking 0.3.1 hardens the reference evidence of this slice. It adds 17 labelled vectors, so `fixtures/governance/`
now holds 46. No record set, questionnaire or rule changes. The new checks only block more; no vector of 0.3.0 changes
its label.

- **Derived mode at every child.** A child with at least one agent step in its subtree (its own steps and those of all
  its descendants) declares exactly the mode derived from that subtree, as the case itself does. A child without an
  agent step in its subtree has no derived mode; its declared mode may not exceed that of its immediate parent. Either
  breach is `DERIVED_MODE_MISMATCH`. The earlier reasons `CHILD_MODE_MISSING` and `SUMMARY_BROADENS_CHILD` still come
  first.
- **Approval identities.** `requestId` and `requesterRef` are stable identifiers, and `approverRefs` is a non-empty list
  of stable identifiers without a repeat. Anything else is `APPROVAL_IDENTITY_INVALID`, decided before self-approval and
  quorum. Fewer approvers than `requiredQuorum` stays `APPROVER_QUORUM_NOT_MET`.
- **A fixed evaluation instant.** Every autonomy case carries `evaluationTime`, a fixed UTC instant. It is never the wall
  clock and never derived from the evidence. An approval counts only when
  `decisionTime <= evaluationTime < expiresAt`; before that it is `APPROVAL_NOT_YET_DECIDED`, at or after expiry it is
  `APPROVAL_EXPIRED`. A case without the instant is refused.
- **Waiver scope.** A waiver scenario names the scope it is assessed for (`assessedScopeId`). A waiver whose `scopeId` or
  `approvalRequestId` is not a stable identifier is `WAIVER_INCOMPLETE`; one for another scope is
  `WAIVER_SCOPE_MISMATCH`. Only a complete waiver for the assessed scope gets the active-waiver reason, and promotion
  stays blocked in every case.

In 0.3.1 the tenant readiness evaluator did not take an evaluation instant. Since 0.3.2 it does, as the next section
says.

## Readiness evaluator: two entry forms

- Acceptance form: `make readiness-evaluate PACK=banking` runs `ci/handlers/ind_bank_003.py readiness-evaluate banking`
  on the shipped synthetic input `tests/fixtures/banking/evaluator/input` and passes only when the canonical verdict
  equals `tests/fixtures/banking/evaluator/expected.json` byte for byte.
- Tenant form: `harness-pack readiness-evaluate <pack_root> --input <dir> --evaluation-time <YYYY-MM-DDTHH:MM:SSZ>`. The
  input directory holds a v1alpha1 `source-inventory.json` and the data members it names. The evaluator measures each
  source, judges it against the pack's DataReadinessPolicy and prints the canonical verdict. The exit code is 0 on READY
  and 1 otherwise. It refuses a symbolic link, a non-regular file or a path that escapes the input directory, and it
  never imports `ci/`.

**Breaking change in 0.3.2:** the tenant form needs `--evaluation-time`. A call without it ends with exit code 2.

### The evaluation instant

The caller gives one fixed UTC instant. It is never the wall clock and never derived from the evidence. Freshness is
this instant minus the source's latest observation, and the verdict's `evaluationTime` repeats it. The acceptance form
passes the shipped input's own fixed instant, 2026-01-15T11:48:00Z.

**Before a run:** a declared time after the evaluation instant is refused, an observation or not. A feed of events with
value dates in the future is therefore refused as a whole, not judged.

### The declared record types

`data/record-types.json` (`banking.data.record-types`) declares, for each source class, the record types and, for each
type, its fields, its identity field, its required fields, the fields that hold an instant, the one that is the
observation time, and its references to other types.

| Source class | Record type | Identity | Observation time | References |
|--------------|-------------|----------|------------------|------------|
| api | product-rate | `recordId` | `observedAt` | none |
| events | transaction | `transactionId` | `bookingTime` (`valueTime` is an instant too) | `accountId` to account |
| files | document | `document` | none (untimed) | none |
| postgresql | account | `account_id` | `observed_at` | `holder_party_id` to party |
| postgresql | party | `party_id` | `observed_at` | none |

A member with rows binds to the one type of its source's class whose fields cover all keys in its rows. No such type, or
more than one, is refused; key order and file names play no part. A member without rows is present and bound to nothing.

### What is measured

- **Duplicates** are counted by the declared identity, over all records of that type in the source. A record whose
  identity is absent, null, blank, not a string or padded with white space is refused. The same holds for a source's own
  `id` in the inventory.
- **Completeness** counts a record only when every declared required field is present and no field is null or blank. A
  named member that is absent makes its source FAIL with `MISSING_DATA`; the members that are present are still
  measured.
- **Classification and provenance** give credit only for a nonblank label and for at least one evidence identifier. A
  label that is not a string, and a null, blank or non-string evidence identifier, are refused.
- **Times:** each declared instant must be there, in full form and a real calendar time, or the input is refused. A time
  in a field that is not declared as an instant is refused too. A source made only of untimed records is observed as of
  the input snapshot, the latest observation in the input. A timed source never takes another source's time.
- **Reconciliation** resolves references against the records of every member, and counts an unresolved one only against
  the source that holds it. An absent, null, blank or non-string reference is unresolved.
- **The policy** is checked before any verdict: exactly the five metrics, each with both bounds as plain decimals, in
  order and in range. A tenant may replace the values.

The evaluator reads but does not judge these members, so changing them has no effect on a decision: in the inventory
`stage`, `synthetic` and each source's `ownerRole`, `custodianRole` and `description`; in the policy `apiVersion`,
`illustrative`, `tenantReplacementRequired`, `decisionPrecedence`, `missingDataReasonCode` and each class's `label`; and
in the record-type declaration `apiVersion` and `synthetic`.

The evaluator and `ci/handlers/ind_bank_002.py` agree on all nine readiness fixtures.

### Known limits

- The input carries no expected record counts. Completeness takes the expected count from the observed count, so it
  cannot fall for records that are missing from the input. Missing records are the tenant's own check.
- The evaluator does not know whether the given instant is the present time. Choosing it is the caller's part.
- Completeness looks at presence, null and blank only. It does not check value types: an amount given as `true` or as an
  empty list counts as present.
- In a `.json` member only `records` is judged. Members beside it are read for the personal-data scan only.

## Non-claims

No legal applicability, approval, connector execution, endpoint or credential; no promotion; no held-out answers; no
personal data; white goods, the dispatcher, the transport and the framework version are unchanged. Packet acceptance
creates candidate and CI evidence only. The tenant readiness evaluator does not compare its evaluation instant with the
clock, and it does not detect records missing from the input (completeness cannot fall for them).
