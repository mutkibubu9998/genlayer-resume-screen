"""Integration tests for ResumeScreen against GLSim (localnet).

Full consensus: leader + validators run the screening with mocked
web/LLM responses (via transaction_context), so no real LLM API key is
needed.

Requires a running simulator: glsim --port 4000 --validators 5
Run: gltest tests/integration/ -v -s --network localnet
"""

import json
import urllib.request

from gltest import create_accounts, get_contract_factory
from gltest.assertions import tx_execution_failed, tx_execution_succeeded

NAME = "Ayesha Rahman"
RESUME_URL = "https://example.com/resumes/ayesha"
RESUME_TEXT = "Ayesha Rahman, BSc Computer Science, 5 years Python backend, Django, PostgreSQL, led a team of 4."
JOB_TITLE = "Senior Backend Engineer"
JOB_URL = "https://example.com/jobs/backend-senior"
JOB_TEXT = "Senior Backend Engineer: 4+ years Python, Django, PostgreSQL, team leadership. BSc required."
GLSIM_URL = "http://127.0.0.1:4000/api"


def _rpc(method, params):
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()
    req = urllib.request.Request(
        GLSIM_URL, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read())
    if "error" in payload:
        raise RuntimeError(f"GLSim RPC {method} failed: {payload['error']}")
    return payload["result"]


def _screen_context(scores):
    """Mocks for screen: resume + job pages and the LLM scores."""
    payload = dict(scores)
    payload["rationale"] = "Screening matches the resume and job description."
    return {
        "validators": [
            {
                "plugin_config": {
                    "mock_web_response": {
                        "nondet_web_request": {
                            RESUME_URL: {
                                "status": 200,
                                "body": "Resume page: Ayesha Rahman, BSc Computer Science, 5 years Python backend.",
                            },
                            JOB_URL: {
                                "status": 200,
                                "body": "Job page: Senior Backend Engineer, 4+ years Python, Django, PostgreSQL.",
                            },
                        }
                    },
                    "mock_response": {
                        "response": {
                            # NOTE (genlayer-test 0.30): the mock layer
                            # auto-parses a JSON-string mock into a dict,
                            # but exec_prompt(response_format="json")
                            # expects the LLM to return JSON *text*, so the
                            # payload is double-encoded here (see direct
                            # tests for the same workaround).
                            ".*screening a candidate.*": json.dumps(
                                json.dumps(payload)
                            )
                        }
                    },
                }
            }
        ],
    }


def _deploy():
    factory = get_contract_factory("ResumeScreen")
    contract = factory.deploy(args=[])
    alice, bob = create_accounts(2)
    return contract, alice, bob


def _register(contract, reporter):
    receipt = contract.connect(reporter).register_candidate(
        args=[NAME, RESUME_URL, RESUME_TEXT, JOB_TITLE, JOB_URL, JOB_TEXT]
    ).transact()
    assert tx_execution_succeeded(receipt)
    return "candidate_0"


def test_full_flow_register_screen_fit():
    contract, alice, bob = _deploy()
    candidate_id = _register(contract, alice)

    candidate = contract.get_candidate(args=[candidate_id]).call()
    assert candidate["status"] == "OPEN"
    assert candidate["resume_url"] == RESUME_URL
    assert candidate["name"] == NAME
    assert candidate["job_title"] == JOB_TITLE
    assert contract.get_candidate_count(args=[]).call() == 1

    # Screen with mocked resume/job pages + LLM scores (full consensus)
    receipt = contract.screen(args=[candidate_id]).transact(
        transaction_context=_screen_context(
            {"skills": 78, "experience": 75, "education": 72, "communication": 75}
        )
    )
    assert tx_execution_succeeded(receipt)
    candidate = contract.get_candidate(args=[candidate_id]).call()
    assert candidate["status"] == "SCREENED"
    assert candidate["total"] == 300
    assert candidate["verdict"] == "fit"
    assert candidate["skills"] == 78
    assert candidate["rationale"] == "Screening matches the resume and job description."
    assert candidate["screened_ts"] > 0


def test_full_flow_screen_strong_fit():
    contract, alice, bob = _deploy()
    candidate_id = _register(contract, alice)

    receipt = contract.screen(args=[candidate_id]).transact(
        transaction_context=_screen_context(
            {"skills": 90, "experience": 88, "education": 85, "communication": 92}
        )
    )
    assert tx_execution_succeeded(receipt)
    candidate = contract.get_candidate(args=[candidate_id]).call()
    assert candidate["status"] == "SCREENED"
    assert candidate["total"] == 355
    assert candidate["verdict"] == "strong-fit"


def test_full_flow_screen_reject():
    contract, alice, bob = _deploy()
    candidate_id = _register(contract, alice)

    receipt = contract.screen(args=[candidate_id]).transact(
        transaction_context=_screen_context(
            {"skills": 40, "experience": 35, "education": 38, "communication": 37}
        )
    )
    assert tx_execution_succeeded(receipt)
    candidate = contract.get_candidate(args=[candidate_id]).call()
    assert candidate["status"] == "SCREENED"
    assert candidate["total"] == 150
    assert candidate["verdict"] == "reject"


def test_close_candidate_owner_only_and_screen_closed_fails():
    contract, alice, bob = _deploy()
    candidate_id = _register(contract, alice)

    # Submitter (alice) is not the contract owner - close must fail
    receipt = contract.connect(alice).close_candidate(args=[candidate_id]).transact()
    assert tx_execution_failed(receipt)
    assert contract.get_candidate(args=[candidate_id]).call()["status"] == "OPEN"

    # Owner (default account) closes the screening
    receipt = contract.close_candidate(args=[candidate_id]).transact()
    assert tx_execution_succeeded(receipt)
    assert contract.get_candidate(args=[candidate_id]).call()["status"] == "CLOSED"

    # A closed screening cannot be screened
    receipt = contract.screen(args=[candidate_id]).transact(
        transaction_context=_screen_context(
            {"skills": 78, "experience": 75, "education": 72, "communication": 75}
        )
    )
    assert tx_execution_failed(receipt)


def test_withdraw_candidate_submitter_only():
    contract, alice, bob = _deploy()
    candidate_id = _register(contract, alice)

    # Someone else (bob) cannot withdraw alice's screening
    receipt = contract.connect(bob).withdraw_candidate(args=[candidate_id]).transact()
    assert tx_execution_failed(receipt)
    assert contract.get_candidate(args=[candidate_id]).call()["status"] == "OPEN"

    # The submitter withdraws their own open screening
    receipt = contract.connect(alice).withdraw_candidate(args=[candidate_id]).transact()
    assert tx_execution_succeeded(receipt)
    assert contract.get_candidate(args=[candidate_id]).call()["status"] == "WITHDRAWN"

    # A withdrawn screening cannot be screened
    receipt = contract.screen(args=[candidate_id]).transact(
        transaction_context=_screen_context(
            {"skills": 78, "experience": 75, "education": 72, "communication": 75}
        )
    )
    assert tx_execution_failed(receipt)


def test_screen_open_only():
    contract, alice, bob = _deploy()

    # Screening a candidate that was never registered fails
    receipt = contract.screen(args=["candidate_99"]).transact(
        transaction_context=_screen_context(
            {"skills": 78, "experience": 75, "education": 72, "communication": 75}
        )
    )
    assert tx_execution_failed(receipt)
