from aisc_salesforce.review_decisions import ReviewDecisionStore


def test_questions_and_answers_survive_store_reopen(tmp_path):
    path = tmp_path / "decisions.sqlite3"
    question = {"kind": "choice", "choices": [{"key": "yes"}, {"key": "no"}]}
    store = ReviewDecisionStore(path)
    store.save_question("session-1", "q-1", "case-1", question)
    store.validate_answer(question, {"kind": "choice", "key": "yes"})
    store.submit_answer(
        "session-1", "q-1", {"kind": "choice", "key": "yes"}, "request-1"
    )

    reopened = ReviewDecisionStore(path)
    assert reopened.get_answer("session-1", "q-1") == {"kind": "choice", "key": "yes"}
    assert reopened.pending_questions("session-1") == ()
    assert reopened.submit_answer(
        "session-1", "q-1", {"kind": "choice", "key": "yes"}, "request-1"
    ) == {"kind": "choice", "key": "yes"}


def test_invalid_answer_and_conflicting_duplicate_are_rejected(tmp_path):
    store = ReviewDecisionStore(tmp_path / "decisions.sqlite3")
    question = {
        "kind": "choice",
        "choices": [{"key": "yes"}, {"key": "no"}],
    }
    store.save_question("s", "q", "case", question)

    try:
        store.validate_answer(question, {"kind": "choice", "key": "maybe"})
    except ValueError:
        pass
    else:
        raise AssertionError("invalid choice was accepted")

    store.submit_answer("s", "q", {"kind": "choice", "key": "yes"}, "r1")
    try:
        store.submit_answer("s", "q", {"kind": "choice", "key": "no"}, "r1")
    except ValueError:
        pass
    else:
        raise AssertionError("conflicting duplicate answer was accepted")

    store.submit_answer("s", "q", {"kind": "choice", "key": "no"}, "r2")
    assert store.get_answer("s", "q") == {"kind": "choice", "key": "no"}


def test_case_claim_is_exclusive_and_owner_can_resume(tmp_path):
    store = ReviewDecisionStore(tmp_path / "decisions.sqlite3")

    assert store.claim_case("case-1", "reviewer-1")
    assert not store.claim_case("case-1", "reviewer-2")
    assert store.claim_case("case-1", "reviewer-1")
    store.release_case("case-1", "reviewer-1")
    assert store.claim_case("case-1", "reviewer-2")


def test_case_claims_coordinate_across_review_sessions(tmp_path):
    staging_root = tmp_path / "staging"
    first_session = ReviewDecisionStore(
        staging_root / "session-1" / "decisions.sqlite3"
    )
    second_session = ReviewDecisionStore(
        staging_root / "session-2" / "decisions.sqlite3"
    )
    shared_claims = ReviewDecisionStore(staging_root / "review_decisions.sqlite3")

    assert shared_claims.claim_case("case-1", "worker-1")
    assert not shared_claims.claim_case("case-1", "worker-2")
    assert first_session.claim_case("case-1", "session-owner")
    assert second_session.claim_case("case-1", "session-owner")
