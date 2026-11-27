# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }

"""ResumeScreen - candidate screening by GenLayer consensus.

Anyone registers a candidate: a name, a resume URL and/or resume text,
a job title, and a job description URL and/or text. Anyone can then
trigger a screening. The leader fetches the resume and job description
pages and an LLM scores the candidate 0-100 across four criteria -
skills match, experience relevance, education/qualifications,
communication/presentation - returning strict JSON plus a short
rationale. The total is the deterministic sum of the four criteria
(0-400) and the verdict band is derived from that total, never taken
from the LLM: strong-fit (>=340), fit (>=280), borderline (>=200),
reject (<200).

Every validator independently re-fetches the same pages and re-runs
the same scoring; the screening is accepted ONLY when the validator
total is within +/-10 points AND the verdict band matches, so no
single leader can set a score alone. Free-text rationales may differ.

State machine:
    OPEN -> SCREENED       (consensus screening stored)
    OPEN -> CLOSED         (contract owner closes the screening)
    SCREENED -> CLOSED     (contract owner closes after screening)
    OPEN -> WITHDRAWN      (the submitter withdraws their own screening)

No money moves in this contract at all: no GEN transfers, no payments,
no payable methods. It is a pure screening primitive - the same
contract serves any candidate and any job because the resume, job
title, job description, URLs, and texts are per-candidate inputs,
not hard-coded prompts.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import genlayer as gl
from genlayer import *
from genlayer.storage import DynArray, TreeMap, allow

# ---------------------------------------------------------------------------
# Error classification (validators compare these prefixes, see _handle_leader_error)
# ---------------------------------------------------------------------------
ERROR_EXPECTED = "[EXPECTED]"  # Business logic (deterministic) - exact match required
ERROR_EXTERNAL = "[EXTERNAL]"  # External API 4xx (deterministic) - exact match required
ERROR_TRANSIENT = "[TRANSIENT]"  # Network/5xx (non-deterministic) - agree if both transient
ERROR_LLM = "[LLM_ERROR]"  # LLM misbehavior - always disagree, force rotation

MAX_NAME_LEN = 200
MAX_JOB_TITLE_LEN = 300
MAX_URL_LEN = 500
MAX_TEXT_LEN = 8000
MAX_CONTEXT_LEN = 2000
PAGE_CHARS = 12000
CRITERIA = ("skills", "experience", "education", "communication")
VERDICTS = ("strong-fit", "fit", "borderline", "reject")

# Verdict bands on the total (sum of four 0-100 scores, range 0-400).
STRONG_FIT_MIN = 340
FIT_MIN = 280
BORDERLINE_MIN = 200


def _verdict_for_total(total: int) -> str:
    if total >= STRONG_FIT_MIN:
        return "strong-fit"
    if total >= FIT_MIN:
        return "fit"
    if total >= BORDERLINE_MIN:
        return "borderline"
    return "reject"


@allow
@dataclass
class Candidate:
    id: str
    submitter: Address
    name: str
    resume_url: str
    resume_text: str
    job_title: str
    job_description_url: str
    job_description_text: str
    status: str  # OPEN | SCREENED | CLOSED | WITHDRAWN
    skills: u256
    experience: u256
    education: u256
    communication: u256
    total: u256
    verdict: str  # "" | strong-fit | fit | borderline | reject
    rationale: str
    created_ts: u256
    screened_ts: u256


class ResumeScreen(gl.contract.Contract):
    owner: Address
    candidate_count: u256
    candidates: TreeMap[str, Candidate]
    candidate_ids: DynArray[str]

    def __init__(self):
        self.owner = gl.message.sender_address
        self.candidate_count = u256(0)

    # ------------------------------------------------------------------
    # Helpers (deterministic)
    # ------------------------------------------------------------------
    def _now(self) -> u256:
        return u256(int(datetime.now(timezone.utc).timestamp()))

    def _get_candidate(self, candidate_id: str) -> Candidate:
        if candidate_id not in self.candidates:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Candidate not found: {candidate_id}"
            )
        return self.candidates[candidate_id]

    def _candidate_to_dict(self, c: Candidate) -> dict:
        return {
            "id": c.id,
            "submitter": c.submitter.as_hex,
            "name": c.name,
            "resume_url": c.resume_url,
            "resume_text": c.resume_text,
            "job_title": c.job_title,
            "job_description_url": c.job_description_url,
            "job_description_text": c.job_description_text,
            "status": c.status,
            "skills": int(c.skills),
            "experience": int(c.experience),
            "education": int(c.education),
            "communication": int(c.communication),
            "total": int(c.total),
            "verdict": c.verdict,
            "rationale": c.rationale,
            "created_ts": int(c.created_ts),
            "screened_ts": int(c.screened_ts),
        }

    def _fetch_page(self, url: str) -> str:
        """Fetch one URL, classifying failures for consensus."""
        res = gl.nondet.web.get(url)
        if res.status == 200:
            pass
        elif 400 <= res.status < 500:
            raise gl.vm.UserError(f"{ERROR_EXTERNAL} URL returned {res.status}: {url}")
        else:
            raise gl.vm.UserError(f"{ERROR_TRANSIENT} URL returned {res.status}: {url}")
        try:
            return res.body.decode("utf-8", errors="ignore")[:PAGE_CHARS]
        except Exception:
            raise gl.vm.UserError(f"{ERROR_TRANSIENT} Page undecodable: {url}")

    def _parse_screening(self, raw) -> dict:
        """Defensively parse the LLM screening JSON (dict or raw string)."""
        if isinstance(raw, dict):
            data = raw
        elif isinstance(raw, str):
            text = raw
            first = text.find("{")
            last = text.rfind("}")
            if first < 0 or last < 0:
                raise gl.vm.UserError(f"{ERROR_LLM} LLM returned no JSON object")
            text = text[first : last + 1]
            text = re.sub(r",(?!\s*?[\{\[\"\'\w])", "", text)
            try:
                data = json.loads(text)
            except Exception:
                raise gl.vm.UserError(f"{ERROR_LLM} LLM JSON unparsable")
        else:
            raise gl.vm.UserError(f"{ERROR_LLM} LLM returned non-dict: {type(raw)}")

        if not isinstance(data, dict):
            raise gl.vm.UserError(f"{ERROR_LLM} LLM JSON is not an object")

        scores = {}
        for criterion in CRITERIA:
            value = data.get(criterion)
            if value is None:
                # Key aliasing - LLMs use alternate names
                aliases = {
                    "skills": ("skills_match", "skills_score"),
                    "experience": ("experience_relevance", "experience_score"),
                    "education": ("education_score", "qualifications"),
                    "communication": ("communication_score", "presentation"),
                }
                for alt in aliases[criterion]:
                    if alt in data:
                        value = data[alt]
                        break
            if value is None:
                raise gl.vm.UserError(
                    f"{ERROR_LLM} Missing '{criterion}'. Keys: {list(data.keys())}"
                )
            try:
                score = int(round(float(str(value).strip())))
            except (ValueError, TypeError):
                raise gl.vm.UserError(
                    f"{ERROR_LLM} Non-numeric '{criterion}': {value}"
                )
            if score < 0 or score > 100:
                raise gl.vm.UserError(
                    f"{ERROR_LLM} '{criterion}' out of range 0-100: {score}"
                )
            scores[criterion] = score

        total = (
            scores["skills"]
            + scores["experience"]
            + scores["education"]
            + scores["communication"]
        )
        verdict = _verdict_for_total(total)

        rationale = data.get("rationale")
        if rationale is None:
            for alt in ("reason", "explanation", "summary"):
                if alt in data:
                    rationale = data[alt]
                    break
        if rationale is None:
            rationale = ""
        if not isinstance(rationale, str):
            rationale = str(rationale)
        return {
            "skills": scores["skills"],
            "experience": scores["experience"],
            "education": scores["education"],
            "communication": scores["communication"],
            "total": total,
            "verdict": verdict,
            "rationale": rationale[:500],
        }

    def _error_text(self, res) -> str:
        """Extract the message text from a VM Result (v0.4 SDK: UserError carries .data, VMError carries .message)."""
        if isinstance(res, gl.vm.UserError):
            data = res.data
            return data if isinstance(data, str) else str(data)
        msg = getattr(res, "message", None)
        return msg if isinstance(msg, str) else str(res)

    def _handle_leader_error(self, leaders_res, leader_fn) -> bool:
        """Canonical error comparison for validators (see write-contract skill)."""
        leader_msg = self._error_text(leaders_res)
        try:
            leader_fn()
            return False  # Leader errored, validator succeeded - disagree
        except gl.vm.UserError as e:
            validator_msg = self._error_text(e)
            if validator_msg.startswith(ERROR_EXPECTED) or validator_msg.startswith(
                ERROR_EXTERNAL
            ):
                return validator_msg == leader_msg
            if validator_msg.startswith(ERROR_TRANSIENT) and leader_msg.startswith(
                ERROR_TRANSIENT
            ):
                return True
            return False
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Register a candidate for screening (anyone may register)
    # ------------------------------------------------------------------
    @gl.public.write
    def register_candidate(
        self,
        name: str,
        resume_url: str,
        resume_text: str,
        job_title: str,
        job_description_url: str,
        job_description_text: str,
    ) -> str:
        name = name.strip()
        if len(name) == 0:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Name is empty")
        if len(name) > MAX_NAME_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Name too long")

        resume_url = resume_url.strip()
        if len(resume_url) > MAX_URL_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Resume URL too long")
        if len(resume_url) > 0 and not (
            resume_url.startswith("http://") or resume_url.startswith("https://")
        ):
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Resume URL must be http(s)")

        resume_text = resume_text.strip()
        if len(resume_text) > MAX_TEXT_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Resume text too long")
        if len(resume_url) == 0 and len(resume_text) == 0:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Provide a resume URL and/or resume text"
            )

        job_title = job_title.strip()
        if len(job_title) == 0:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Job title is empty")
        if len(job_title) > MAX_JOB_TITLE_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Job title too long")

        job_description_url = job_description_url.strip()
        if len(job_description_url) > MAX_URL_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Job description URL too long")
        if len(job_description_url) > 0 and not (
            job_description_url.startswith("http://")
            or job_description_url.startswith("https://")
        ):
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Job description URL must be http(s)"
            )

        job_description_text = job_description_text.strip()
        if len(job_description_text) > MAX_TEXT_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Job description text too long")
        if len(job_description_url) == 0 and len(job_description_text) == 0:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Provide a job description URL and/or job description text"
            )

        candidate_id = f"candidate_{int(self.candidate_count)}"
        candidate = Candidate(
            id=candidate_id,
            submitter=gl.message.sender_address,
            name=name,
            resume_url=resume_url,
            resume_text=resume_text,
            job_title=job_title,
            job_description_url=job_description_url,
            job_description_text=job_description_text,
            status="OPEN",
            skills=u256(0),
            experience=u256(0),
            education=u256(0),
            communication=u256(0),
            total=u256(0),
            verdict="",
            rationale="",
            created_ts=self._now(),
            screened_ts=u256(0),
        )
        self.candidates[candidate_id] = candidate
        self.candidate_ids.append(candidate_id)
        self.candidate_count = self.candidate_count + u256(1)
        return candidate_id

    # ------------------------------------------------------------------
    # Screen a candidate by consensus
    # ------------------------------------------------------------------
    @gl.public.write
    def screen(self, candidate_id: str) -> dict:
        candidate = self._get_candidate(candidate_id)
        if candidate.status != "OPEN":
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Candidate is not open: {candidate.status}"
            )

        name = candidate.name
        resume_url = candidate.resume_url
        resume_text = candidate.resume_text
        job_title = candidate.job_title
        job_description_url = candidate.job_description_url
        job_description_text = candidate.job_description_text

        def leader_fn() -> dict:
            resume_parts = []
            if len(resume_url) > 0:
                resume_parts.append(self._fetch_page(resume_url))
            if len(resume_text) > 0:
                resume_parts.append(resume_text)
            resume_material = "\n\n".join(resume_parts)

            job_parts = []
            if len(job_description_url) > 0:
                job_parts.append(self._fetch_page(job_description_url))
            if len(job_description_text) > 0:
                job_parts.append(job_description_text)
            job_material = "\n\n".join(job_parts)

            prompt = f"""You are screening a candidate for a job. Judge ONLY from the resume and the job description below; do not assume facts that are not in them.
Candidate name: {name}
Job title: {job_title}
Resume:
{resume_material}
Job description:
{job_material}

Score the candidate 0-100 on each of four criteria: skills (does the candidate's skill set match what the job asks for?), experience (is the candidate's experience relevant and deep enough for this role?), education (do the candidate's education and qualifications meet the job's requirements?), communication (is the resume clearly written and well presented?). Score what you can see in the resume and job description; do not invent qualifications. Respond with JSON only, nothing else:
{{"skills": <0-100>, "experience": <0-100>, "education": <0-100>, "communication": <0-100>, "rationale": "<one sentence summarising the scores>"}}"""
            raw = gl.nondet.exec_prompt(prompt, response_format="json")
            return self._parse_screening(raw)

        def validator_fn(leaders_res: gl.vm.Result) -> bool:
            if not isinstance(leaders_res, gl.vm.Return):
                return self._handle_leader_error(leaders_res, leader_fn)
            try:
                mine = leader_fn()
            except gl.vm.UserError:
                return False
            except Exception:
                return False
            leader_data = leaders_res.calldata
            if not isinstance(leader_data, dict):
                return False
            # Agreement rule: the total must agree within +/-10 points AND
            # the verdict band (derived from the total) must match. The
            # four individual scores and the rationale may differ.
            leader_total = leader_data.get("total")
            mine_total = mine.get("total")
            if leader_total is None or mine_total is None:
                return False
            if abs(int(leader_total) - int(mine_total)) > 10:
                return False
            if leader_data.get("verdict") != mine.get("verdict"):
                return False
            return True

        result = gl.vm.run_nondet(leader_fn, validator_fn)

        candidate.skills = u256(result["skills"])
        candidate.experience = u256(result["experience"])
        candidate.education = u256(result["education"])
        candidate.communication = u256(result["communication"])
        candidate.total = u256(result["total"])
        candidate.verdict = result["verdict"]
        candidate.rationale = result.get("rationale", "")
        candidate.status = "SCREENED"
        candidate.screened_ts = self._now()
        self.candidates[candidate_id] = candidate
        return {
            "skills": int(candidate.skills),
            "experience": int(candidate.experience),
            "education": int(candidate.education),
            "communication": int(candidate.communication),
            "total": int(candidate.total),
            "verdict": candidate.verdict,
            "rationale": candidate.rationale,
        }

    # ------------------------------------------------------------------
    # Contract owner closes a screening (OPEN or SCREENED)
    # ------------------------------------------------------------------
    @gl.public.write
    def close_candidate(self, candidate_id: str) -> None:
        candidate = self._get_candidate(candidate_id)
        if gl.message.sender_address != self.owner:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Only the owner can close a screening"
            )
        if candidate.status == "CLOSED":
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Screening is already closed")
        if candidate.status == "WITHDRAWN":
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Screening was withdrawn")

        candidate.status = "CLOSED"
        self.candidates[candidate_id] = candidate

    # ------------------------------------------------------------------
    # The submitter withdraws their own open screening
    # ------------------------------------------------------------------
    @gl.public.write
    def withdraw_candidate(self, candidate_id: str) -> None:
        candidate = self._get_candidate(candidate_id)
        if gl.message.sender_address != candidate.submitter:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Only the submitter can withdraw a screening"
            )
        if candidate.status != "OPEN":
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Only an open screening can be withdrawn: {candidate.status}"
            )

        candidate.status = "WITHDRAWN"
        self.candidates[candidate_id] = candidate

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------
    @gl.public.view
    def get_candidate(self, candidate_id: str) -> dict:
        return self._candidate_to_dict(self._get_candidate(candidate_id))

    @gl.public.view
    def list_candidates(self) -> dict:
        return {
            "candidates": [
                self._candidate_to_dict(self.candidates[cid])
                for cid in self.candidate_ids
            ]
        }

    @gl.public.view
    def get_candidate_count(self) -> u256:
        return self.candidate_count
