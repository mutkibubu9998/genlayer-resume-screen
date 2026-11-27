# ResumeScreen — Candidate Screening by GenLayer Consensus

A standalone GenLayer Intelligent Contract that screens job
candidates: anyone registers a candidate (name, resume URL and/or
resume text, job title, job description URL and/or text), and anyone
can trigger a screening. The leader fetches the resume and job
description pages and an LLM scores the candidate 0–100 across four
criteria — skills match, experience relevance,
education/qualifications, communication/presentation — returning
strict JSON plus a short rationale. The total is the deterministic
sum of the four criteria (0–400) and the verdict band is derived from
that total, never taken from the LLM: `strong-fit` (>=340), `fit`
(>=280), `borderline` (>=200), `reject` (<200).

**Deployed on StudioNet (fee-charging Studio v0.123 / Consensus v0.6):**
DEPLOYED + VERIFIED 2026-11-27 ~09:25 Dhaka — contract
0xA39bC5D5bB765Ae38Fb61001d08f865f14D5539B, tx
0x2ff89e380407e87023b5bc8f4a0978c262287f1a94f158902a381508c80b1d67,
consensus ACCEPTED (3/5 validators AGREE, 2 idle). Schema verified
(7 methods), `get_candidate_count` = 0. Deploy went through the local
forward proxy (127.0.0.1:18080) — see Deploy section.

## How it works

1. **Anyone registers a candidate** (`register_candidate`): name,
   resume URL and/or resume text, job title, job description URL
   and/or text. At least one resume source and at least one job
   description source are required; URLs must be http(s).
2. **Anyone triggers a screening** (`screen`). The leader fetches the
   resume and job description pages (when URLs are given) and an LLM
   scores the candidate across the four criteria.
3. **Validators independently re-fetch the same pages and re-run the
   same scoring.** The custom comparative validator accepts the
   screening only when the validator total is within +/-10 points AND
   the verdict band matches — no single leader can set a score alone.
   The four individual scores and the rationale may differ.
4. **The contract owner can close a screening** (`close_candidate`),
   from OPEN or SCREENED state. **The submitter can withdraw their
   own open screening** (`withdraw_candidate`).

No money moves in this contract at all: no GEN transfers, no payments,
no payable methods. It is a pure screening primitive — the same
contract serves any candidate and any job because the resume, job
title, job description, URLs, and texts are per-candidate inputs,
not hard-coded prompts.

## State machine

```
OPEN ──screen (consensus scores + verdict)──▶ SCREENED
  │                                              │
  ├──────────────close_candidate─────────────────┘──▶ CLOSED
  │
  └──────────────withdraw_candidate (submitter)──────▶ WITHDRAWN
```

(close_candidate is owner-only and works from OPEN or SCREENED;
withdraw_candidate is submitter-only and works from OPEN only.)

## Why this is a reusable primitive, not a thin LLM wrapper

- The candidate, the screening, and the state transition are all
  on-chain and gated by independent validator re-verification of the
  same resume and job pages — the LLM never decides alone.
- Equivalence is comparative on the decision fields (total within
  +/-10 AND verdict band match); individual criterion scores and the
  rationale may differ.
- The verdict band is derived deterministically from the total by the
  contract, not read from the LLM; the contract validates each LLM
  score (integer, 0–100, all four criteria present, with key aliases)
  — invalid LLM output is an LLM error, not a stored screening.
- Error classification follows the GenLayer convention
  (`[EXPECTED]` / `[EXTERNAL]` / `[TRANSIENT]` / `[LLM_ERROR]`) so
  validators compare failure paths correctly.
- The contract is generic: one deployment serves any candidate and
  any job.

## Contract methods

| Method | Type | Description |
|---|---|---|
| `register_candidate(name, resume_url, resume_text, job_title, job_description_url, job_description_text)` | write | Register a candidate (anyone), returns `candidate_N` |
| `screen(candidate_id)` | write | Consensus screening, returns 4 scores + total + verdict + rationale |
| `close_candidate(candidate_id)` | write | Owner closes a screening |
| `withdraw_candidate(candidate_id)` | write | Submitter withdraws their own open screening |
| `get_candidate(candidate_id)` | view | Full candidate record |
| `list_candidates()` | view | All candidates |
| `get_candidate_count()` | view | Number of candidates |

## Tests

```bash
# Direct mode (fast, in-memory; leader only, mocked web/LLM)
.venv/bin/python -m pytest tests/direct/ -v

# Integration (GLSim, full leader + validator consensus)
.venv/bin/glsim --port 4000 --validators 5
.venv/bin/gltest tests/integration/ -v -s --network localnet
```

(The project venv is shared with the peer-review project
`~/workspace/genlayer/peer-review/.venv` — same toolchain
genlayer-py 0.19.0 / genlayer-test 0.30.0; see `requirements.txt`.)

- Direct: 10 tests — registration + validation, text-only
  registration, screen strong-fit, all four verdict bands, band
  boundaries (340/280/200), LLM validation, close (owner-only),
  close after screening, withdraw (submitter-only, OPEN only).
- Integration: 6 tests — full register → screen fit flow, screen
  strong-fit flow, screen reject flow, close owner-only + screen of
  a closed screening fails, withdraw submitter-only + screen of a
  withdrawn screening fails, screen of an unregistered candidate
  fails.

## Toolchain note — StudioNet is Consensus v0.6 / Studio v0.123

StudioNet is on the v0.6 line (fee-charging). Fee-less deploys are
rejected with `FeeValueMustBeNonZero`, and the old runner hash
(`py-genlayer:1jb45aa8...`) is gone from GenVM v0.6.0. This project
uses:

- Runner: `py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0`
- genlayer-py 0.19.0 / genlayer-test 0.30.0, CLI 0.40.0.
- v0.4 SDK API changes applied to the contract: `import genlayer as gl`
  plus `from genlayer.storage import DynArray, TreeMap, allow`;
  `@allow` replaces `@allow_storage`; `gl.contract.Contract` replaces
  `gl.Contract`; `gl.vm.run_nondet` replaces `run_nondet_unsafe`;
  `gl.vm.UserError` carries `.data`, not `.message`.
- `genvm-lint` 0.11.0 (latest on PyPI) cannot validate the new runner
  (its SDK loader looks for a `.tar` runner that no longer exists):
  AST lint passes 3/3, SDK validation errors with E101. The direct +
  integration tests running on the real GenVM v0.6.0 runner are the
  effective validation until a newer linter ships. Note: on this VM the
  user-site `genvm-lint` lost its module path after a VM restart; run
  it as `PYTHONPATH=$HOME/.local/lib/python3.12/site-packages python3
  ~/.local/bin/genvm-lint check contracts/resumescreen.py`.
  The contract file is pure ASCII, verified with `file` before testing.
- Test-harness workarounds for this toolchain pair (documented in the
  test files): direct + GLSim LLM mocks must double-encode the JSON
  payload (the mock layer auto-parses JSON once, the SDK parses again);
  the integration conftest patches `make_calldata_object` to the legacy
  `{"method": ...}` shape because the GLSim bundled with genlayer-test
  0.30.0 rejects the `{"": ...}` shape with "No method in calldata".

## Deploy (StudioNet, Consensus v0.6 — fee-charging, 0 GEN still works)

Studio v0.123 charges protocol fees, but a 0-GEN account can still
deploy: Studio credits the fee shortfall before debiting it, and unused
budget is refunded at finalization. Every deploy must carry a fee
distribution. The deploy below uses the distribution from StudioNet's
own `sim_getFeeConfig` defaults, with `executionBudgetPerRound` raised
to 10x the floor: the floor budget (78,852,000,000,000) fails the deploy
(leader execution runs out of budget — the deploy consumes
78,999,000,000,000), while 788,520,000,000,000 succeeds (verified on
the TranslationCheck deploy 2026-11-25 and the PeerReview deploy
2026-11-26).

```bash
genlayer network set studionet
printf '%s\n' "$(cat ~/workspace/genlayer/.builder-account-password)" | genlayer deploy \
  --contract contracts/resumescreen.py \
  --fees '{"distribution":{"leaderTimeunitsAllocation":"100","validatorTimeunitsAllocation":"200","appealRounds":"0","executionBudgetPerRound":"788520000000000","executionConsumed":"0","totalMessageFees":"0","rotations":["0"],"maxPriceGenPerTimeUnit":"2","storageFeeMaxGasPrice":"300000000","receiptFeeMaxGasPrice":"300000000"}}'
```

> Note: pipe the password with a trailing newline (`printf '%s\n'`)
> — piping the file with `cat` alone (no newline) makes the CLI reject
> the password as invalid. The deploy was done with the CLI 0.40.0
> command shown here.

> Deploy note: the VM egress proxy is too slow (10–16s/request) for
> the CLI's 5s proxy-tunnel timeout, so direct deploys fail with
> `Connection to establish proxy tunnel timed out after 5000ms`
> reading the Studio chain id from https://studio.genlayer.com/api.
> Deploy through the local forward proxy
> (~/workspace/shot/forward.mjs, port 18080): start it with
> `node ~/workspace/shot/forward.mjs` and set HTTPS_PROXY /
> HTTP_PROXY / ALL_PROXY to http://127.0.0.1:18080 first.

`fee-profile.json` was generated by `gltest --fee-profile` against local
GLSim, but local GLSim has fees disabled so it measures all zeros; its
`deploy` entry was then set to the values that succeeded on StudioNet
(see above). Method entries remain the local (zero) measurements.

## License

MIT — see [LICENSE](LICENSE).
