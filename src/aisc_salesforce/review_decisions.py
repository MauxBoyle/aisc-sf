"""Durable coordination for resumable Profile Update review decisions."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PendingDecision:
    """One saved question waiting for an answer."""

    session_id: str
    question_id: str
    case_id: str
    question: dict[str, Any]


class ReviewDecisionPending(RuntimeError):
    """Signal that review paused after persisting a question for an external UI."""

    def __init__(self, pending: PendingDecision):
        self.pending = pending
        super().__init__(f"Review is waiting for an answer to {pending.question_id}.")


class ReviewDecisionStore:
    """Store questions, idempotent answers, and exclusive Case claims in SQLite."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS questions (
                    session_id TEXT NOT NULL,
                    question_id TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (session_id, question_id)
                );
                CREATE TABLE IF NOT EXISTS answers (
                    session_id TEXT NOT NULL,
                    question_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    PRIMARY KEY (session_id, question_id),
                    UNIQUE (session_id, idempotency_key),
                    FOREIGN KEY (session_id, question_id)
                        REFERENCES questions(session_id, question_id)
                );
                CREATE TABLE IF NOT EXISTS answer_submissions (
                    session_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    PRIMARY KEY (session_id, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS case_claims (
                    case_id TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    claimed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def save_question(
        self,
        session_id: str,
        question_id: str,
        case_id: str,
        question: dict[str, Any],
    ) -> PendingDecision:
        """Persist a question before presenting it to a reviewer."""
        payload = json.dumps(question, ensure_ascii=False, sort_keys=True)
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO questions(session_id, question_id, case_id, payload)
                   VALUES (?, ?, ?, ?) ON CONFLICT(session_id, question_id)
                   DO NOTHING""",
                (session_id, question_id, case_id, payload),
            )
            saved = connection.execute(
                "SELECT case_id, payload FROM questions WHERE session_id=? AND question_id=?",
                (session_id, question_id),
            ).fetchone()
        if saved["case_id"] != case_id or saved["payload"] != payload:
            raise ValueError("A saved review question changed during resume.")
        return PendingDecision(session_id, question_id, case_id, question)

    def validate_answer(self, question: dict[str, Any], answer: dict[str, Any]) -> None:
        """Reject malformed or unavailable choices before an answer is stored."""
        if question.get("kind") == "choice":
            detail = question.get("question", question)
            allowed = {choice["key"] for choice in detail.get("choices", [])}
            if answer.get("kind") != "choice" or answer.get("key") not in allowed:
                raise ValueError(
                    "Answer is not one of this question's allowed choices."
                )
        elif question.get("kind") == "free_text":
            if answer.get("kind") != "free_text" or not isinstance(
                answer.get("text"), str
            ):
                raise ValueError("This question requires a text answer.")
        elif question.get("kind") == "acknowledgement":
            if answer.get("kind") != "acknowledgement":
                raise ValueError("This question requires an acknowledgement.")
        else:
            raise ValueError("Unsupported saved question type.")

    def submit_answer(
        self,
        session_id: str,
        question_id: str,
        answer: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Save an answer once; identical retries return the original answer."""
        payload = json.dumps(answer, ensure_ascii=False, sort_keys=True)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            question = connection.execute(
                "SELECT payload FROM questions WHERE session_id=? AND question_id=?",
                (session_id, question_id),
            ).fetchone()
            if question is None:
                connection.rollback()
                raise KeyError(f"Unknown review question: {question_id}")
            self.validate_answer(json.loads(question["payload"]), answer)
            prior_submission = connection.execute(
                "SELECT answer FROM answer_submissions WHERE session_id=? AND idempotency_key=?",
                (session_id, idempotency_key),
            ).fetchone()
            if prior_submission is not None:
                connection.commit()
                if prior_submission["answer"] != payload:
                    raise ValueError(
                        "An idempotency key cannot be reused for a different answer."
                    )
                return json.loads(prior_submission["answer"])
            connection.execute(
                "INSERT INTO answer_submissions(session_id, idempotency_key, answer) VALUES (?, ?, ?)",
                (session_id, idempotency_key, payload),
            )
            connection.execute(
                """INSERT INTO answers(session_id, question_id, idempotency_key, answer)
                   VALUES (?, ?, ?, ?) ON CONFLICT(session_id, question_id)
                   DO UPDATE SET idempotency_key=excluded.idempotency_key,
                                 answer=excluded.answer""",
                (session_id, question_id, idempotency_key, payload),
            )
            connection.commit()
        return answer

    def get_answer(self, session_id: str, question_id: str) -> dict[str, Any] | None:
        """Return an already-submitted answer, if one exists."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT answer FROM answers WHERE session_id=? AND question_id=?",
                (session_id, question_id),
            ).fetchone()
        return json.loads(row["answer"]) if row is not None else None

    def pending_questions(self, session_id: str) -> tuple[PendingDecision, ...]:
        """List unanswered questions in creation order."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT q.question_id, q.case_id, q.payload FROM questions q
                   LEFT JOIN answers a USING(session_id, question_id)
                   WHERE q.session_id=? AND a.question_id IS NULL
                   ORDER BY q.rowid""",
                (session_id,),
            ).fetchall()
        return tuple(
            PendingDecision(
                session_id,
                row["question_id"],
                row["case_id"],
                json.loads(row["payload"]),
            )
            for row in rows
        )

    def claim_case(self, case_id: str, owner: str) -> bool:
        """Atomically claim a Case unless another reviewer owns it."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT owner FROM case_claims WHERE case_id=?", (case_id,)
            ).fetchone()
            if row is not None and row["owner"] != owner:
                connection.rollback()
                return False
            connection.execute(
                """INSERT INTO case_claims(case_id, owner) VALUES (?, ?)
                   ON CONFLICT(case_id) DO NOTHING""",
                (case_id, owner),
            )
            connection.commit()
        return True

    def release_case(self, case_id: str, owner: str) -> None:
        """Release a Case claim held by this reviewer."""
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM case_claims WHERE case_id=? AND owner=?", (case_id, owner)
            )
