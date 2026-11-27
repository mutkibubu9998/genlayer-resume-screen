"""Direct-mode tests for ResumeScreen.

Fast, in-memory (~30ms). Leader function only - validator logic is NOT
exercised here (see tests/integration for full consensus). All web/LLM
calls are mocked.
"""

import json

NAME = "Ayesha Rahman"
RESUME_URL = "https://example.com/resumes/ayesha"
RESUME_TEXT = "Ayesha Rahman, BSc Computer Science, 5 years Python backend, Django, PostgreSQL, led a team of 4."
JOB_TITLE = "Senior Backend Engineer"
JOB_URL = "https://example.com/jobs/backend-senior"
JOB_TEXT = "Senior Backend Engineer: 4+ years Python, Django, PostgreSQL, team leadership. BSc required."


def _hex(addr) -> str:
    """Raw 20-byte test address -> 0x-prefixed hex (contract returns checksummed)."""
    return "0x" + bytes(addr).hex()


def _register(contract, direct_vm, requester, name=NAME, resume_url=RESUME_URL,
              resume_text=RESUME_TEXT, job_title=JOB_TITLE,
              job_url=JOB_URL, job_text=JOB_TEXT):
    direct_vm.sender = requester
    return contract.register_candidate(
        name, resume_url, resume_text, job_title, job_url, job_text)


def _mock_screening(direct_vm, scores, resume_page="Resume page: Ayesha Rahman, BSc Computer Science, 5 years Python backend.",
                    job_page="Job page: Senior Backend Engineer, 4+ years Python, Django, PostgreSQL."):
    # NOTE (genlayer-test 0.30): mock_llm auto-parses a JSON-string mock into
    # a dict, but the v0.4 SDK's exec_prompt(response_format="json") expects
    # the LLM to return JSON *text*, so the payload must be double-encoded:
    # the mock layer parses once (back to JSON text) and the SDK parses again.
    direct_vm.mock_web(
        r".*example\.com/resumes/ayesha.*",
        {"status": 200, "body": resume_page},
    )
    direct_vm.mock_web(
        r".*example\.com/jobs/backend-senior.*",
        {"status": 200, "body": job_page},
    )
    payload = dict(scores)
    payload["rationale"] = "Screening matches the resume and job description."
    direct_vm.mock_llm(
        r".*screening a candidate.*",
        json.dumps(json.dumps(payload)),
    )


def test_register_candidate(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/resumescreen.py")

    candidate_id = _register(contract, direct_vm, direct_alice)
    assert candidate_id == "candidate_0"
    assert contract.get_candidate_count() == 1

    c = contract.get_candidate(candidate_id)
    assert c["submitter"].lower() == _hex(direct_alice).lower()
    assert c["name"] == NAME
    assert c["resume_url"] == RESUME_URL
    assert c["resume_text"] == RESUME_TEXT
    assert c["job_title"] == JOB_TITLE
    assert c["job_description_url"] == JOB_URL
    assert c["job_description_text"] == JOB_TEXT
    assert c["status"] == "OPEN"
    assert c["verdict"] == ""
    assert c["total"] == 0
    assert c["screened_ts"] == 0

    listed = contract.list_candidates()
    assert len(listed["candidates"]) == 1
    assert listed["candidates"][0]["id"] == "candidate_0"

    # A second submitter (bob) can register too - anyone may register
    candidate_id2 = _register(contract, direct_vm, direct_bob)
    assert candidate_id2 == "candidate_1"
    assert contract.get_candidate_count() == 2
    assert contract.get_candidate("candidate_1")["submitter"].lower() == _hex(direct_bob).lower()


def test_register_candidate_text_only(direct_vm, direct_deploy, direct_alice):
    """A candidate with texts only (no URLs) registers fine."""
    contract = direct_deploy("contracts/resumescreen.py")
    candidate_id = _register(contract, direct_vm, direct_alice,
                             resume_url="", job_url="")
    c = contract.get_candidate(candidate_id)
    assert c["resume_url"] == ""
    assert c["job_description_url"] == ""
    assert c["status"] == "OPEN"


def test_register_candidate_validation(direct_vm, direct_deploy, direct_alice):
    contract = direct_deploy("contracts/resumescreen.py")
    direct_vm.sender = direct_alice

    with direct_vm.expect_revert("[EXPECTED] Name is empty"):
        contract.register_candidate("   ", RESUME_URL, RESUME_TEXT, JOB_TITLE, JOB_URL, JOB_TEXT)
    with direct_vm.expect_revert("[EXPECTED] Name too long"):
        contract.register_candidate("x" * 201, RESUME_URL, RESUME_TEXT, JOB_TITLE, JOB_URL, JOB_TEXT)
    with direct_vm.expect_revert("[EXPECTED] Provide a resume URL and/or resume text"):
        contract.register_candidate(NAME, "", "", JOB_TITLE, JOB_URL, JOB_TEXT)
    with direct_vm.expect_revert("[EXPECTED] Resume URL must be http(s)"):
        contract.register_candidate(NAME, "ftp://example.com/resume", "", JOB_TITLE, JOB_URL, JOB_TEXT)
    with direct_vm.expect_revert("[EXPECTED] Job title is empty"):
        contract.register_candidate(NAME, RESUME_URL, RESUME_TEXT, "  ", JOB_URL, JOB_TEXT)
    with direct_vm.expect_revert("[EXPECTED] Provide a job description URL and/or job description text"):
        contract.register_candidate(NAME, RESUME_URL, RESUME_TEXT, JOB_TITLE, "", "")
    with direct_vm.expect_revert("[EXPECTED] Job description URL must be http(s)"):
        contract.register_candidate(NAME, RESUME_URL, RESUME_TEXT, JOB_TITLE, "ftp://example.com/job", "")
    with direct_vm.expect_revert("[EXPECTED] Candidate not found: candidate_99"):
        contract.get_candidate("candidate_99")


def test_screen_strong_fit(direct_vm, direct_deploy, direct_alice):
    contract = direct_deploy("contracts/resumescreen.py")
    candidate_id = _register(contract, direct_vm, direct_alice)

    # Cannot screen a candidate that does not exist
    with direct_vm.expect_revert("[EXPECTED] Candidate not found: candidate_99"):
        contract.screen("candidate_99")

    _mock_screening(direct_vm, {"skills": 90, "experience": 88, "education": 85, "communication": 92})
    result = contract.screen(candidate_id)
    assert result["skills"] == 90
    assert result["experience"] == 88
    assert result["education"] == 85
    assert result["communication"] == 92
    assert result["total"] == 355
    assert result["verdict"] == "strong-fit"
    c = contract.get_candidate(candidate_id)
    assert c["status"] == "SCREENED"
    assert c["verdict"] == "strong-fit"
    assert c["screened_ts"] > 0

    # Screening twice reverts
    with direct_vm.expect_revert("[EXPECTED] Candidate is not open"):
        contract.screen(candidate_id)


def test_screen_all_verdict_bands(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/resumescreen.py")
    c0 = _register(contract, direct_vm, direct_alice)
    c1 = _register(contract, direct_vm, direct_bob)
    direct_vm.sender = direct_alice
    c2 = contract.register_candidate(
        "Bilal Ahmed", RESUME_URL, RESUME_TEXT, JOB_TITLE, JOB_URL, JOB_TEXT
    )

    # fit: total 300 (75 avg)
    _mock_screening(direct_vm, {"skills": 78, "experience": 75, "education": 72, "communication": 75})
    result = contract.screen(c0)
    assert result["total"] == 300
    assert result["verdict"] == "fit"
    assert contract.get_candidate(c0)["status"] == "SCREENED"

    # borderline: total 230 (57.5 avg)
    direct_vm.clear_mocks()
    _mock_screening(direct_vm, {"skills": 60, "experience": 58, "education": 55, "communication": 57})
    result = contract.screen(c1)
    assert result["total"] == 230
    assert result["verdict"] == "borderline"

    # reject: total 150 (37.5 avg)
    direct_vm.clear_mocks()
    _mock_screening(direct_vm, {"skills": 40, "experience": 35, "education": 38, "communication": 37})
    result = contract.screen(c2)
    assert result["total"] == 150
    assert result["verdict"] == "reject"
    assert contract.get_candidate(c2)["verdict"] == "reject"


def test_screen_band_boundaries(direct_vm, direct_deploy, direct_alice):
    """Verdict bands are derived from the total, at the exact thresholds."""
    contract = direct_deploy("contracts/resumescreen.py")
    ids = [_register(contract, direct_vm, direct_alice) for _ in range(3)]
    # 340 -> strong-fit (85 avg), 280 -> fit (70 avg), 200 -> borderline (50 avg)
    for candidate_id, scores, verdict in [
        (ids[0], {"skills": 85, "experience": 85, "education": 85, "communication": 85}, "strong-fit"),
        (ids[1], {"skills": 70, "experience": 70, "education": 70, "communication": 70}, "fit"),
        (ids[2], {"skills": 50, "experience": 50, "education": 50, "communication": 50}, "borderline"),
    ]:
        direct_vm.clear_mocks()
        _mock_screening(direct_vm, scores)
        result = contract.screen(candidate_id)
        assert result["verdict"] == verdict, (scores, result)


def test_screen_llm_validation(direct_vm, direct_deploy, direct_alice):
    """Out-of-range scores, missing criteria and non-numeric scores are LLM errors."""
    contract = direct_deploy("contracts/resumescreen.py")
    candidate_id = _register(contract, direct_vm, direct_alice)

    # Score above 100
    _mock_screening(direct_vm, {"skills": 120, "experience": 80, "education": 80, "communication": 80})
    with direct_vm.expect_revert("[LLM_ERROR] 'skills' out of range 0-100"):
        contract.screen(candidate_id)

    # Score below 0
    direct_vm.clear_mocks()
    _mock_screening(direct_vm, {"skills": 80, "experience": -5, "education": 80, "communication": 80})
    with direct_vm.expect_revert("[LLM_ERROR] 'experience' out of range 0-100"):
        contract.screen(candidate_id)

    # Missing criterion
    direct_vm.clear_mocks()
    _mock_screening(direct_vm, {"skills": 80, "experience": 80, "education": 80})
    with direct_vm.expect_revert("[LLM_ERROR] Missing 'communication'"):
        contract.screen(candidate_id)

    # Non-numeric score
    direct_vm.clear_mocks()
    _mock_screening(direct_vm, {"skills": "high", "experience": 80, "education": 80, "communication": 80})
    with direct_vm.expect_revert("[LLM_ERROR] Non-numeric 'skills'"):
        contract.screen(candidate_id)


def test_close_candidate(direct_vm, direct_deploy, direct_alice, direct_bob, direct_owner):
    contract = direct_deploy("contracts/resumescreen.py")
    candidate_id = _register(contract, direct_vm, direct_alice)

    # The submitter (alice) is NOT the contract owner here (deployer is the
    # default test account), so closing as alice must revert
    direct_vm.sender = direct_alice
    with direct_vm.expect_revert("[EXPECTED] Only the owner can close a screening"):
        contract.close_candidate(candidate_id)

    # Owner closes an OPEN candidate
    direct_vm.sender = direct_owner
    contract.close_candidate(candidate_id)
    assert contract.get_candidate(candidate_id)["status"] == "CLOSED"

    # Cannot close twice
    with direct_vm.expect_revert("[EXPECTED] Screening is already closed"):
        contract.close_candidate(candidate_id)

    # A closed candidate cannot be screened
    with direct_vm.expect_revert("[EXPECTED] Candidate is not open"):
        contract.screen(candidate_id)


def test_close_after_screen(direct_vm, direct_deploy, direct_alice, direct_owner):
    contract = direct_deploy("contracts/resumescreen.py")
    candidate_id = _register(contract, direct_vm, direct_alice)
    _mock_screening(direct_vm, {"skills": 78, "experience": 75, "education": 72, "communication": 75})
    result = contract.screen(candidate_id)
    assert result["verdict"] == "fit"

    # Owner closes after screening; the scores and verdict are kept
    direct_vm.sender = direct_owner
    contract.close_candidate(candidate_id)
    c = contract.get_candidate(candidate_id)
    assert c["status"] == "CLOSED"
    assert c["verdict"] == "fit"
    assert c["total"] == 300
    assert c["skills"] == 78


def test_withdraw_candidate(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/resumescreen.py")
    candidate_id = _register(contract, direct_vm, direct_alice)

    # Someone else (bob) cannot withdraw alice's screening
    direct_vm.sender = direct_bob
    with direct_vm.expect_revert("[EXPECTED] Only the submitter can withdraw a screening"):
        contract.withdraw_candidate(candidate_id)

    # The submitter withdraws their own open screening
    direct_vm.sender = direct_alice
    contract.withdraw_candidate(candidate_id)
    assert contract.get_candidate(candidate_id)["status"] == "WITHDRAWN"

    # A withdrawn screening cannot be screened or withdrawn again
    with direct_vm.expect_revert("[EXPECTED] Candidate is not open"):
        contract.screen(candidate_id)
    with direct_vm.expect_revert("[EXPECTED] Only an open screening can be withdrawn"):
        contract.withdraw_candidate(candidate_id)

    # A screened candidate cannot be withdrawn
    candidate_id2 = _register(contract, direct_vm, direct_alice)
    _mock_screening(direct_vm, {"skills": 78, "experience": 75, "education": 72, "communication": 75})
    contract.screen(candidate_id2)
    with direct_vm.expect_revert("[EXPECTED] Only an open screening can be withdrawn"):
        contract.withdraw_candidate(candidate_id2)
