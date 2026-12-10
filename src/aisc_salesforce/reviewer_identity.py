"""Represent verified human attribution separately from Salesforce credentials."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReviewerIdentity:
    """A human actor identity suitable for recording in review audit artifacts."""

    reviewer_id: str
    provider: str
    verified: bool

    @classmethod
    def unknown(cls) -> ReviewerIdentity:
        """Return the safe identity used when a CLI actor was not verified."""
        return cls("unknown", "unknown", False)

    @classmethod
    def verified(cls, reviewer_id: str, provider: str) -> ReviewerIdentity:
        """Build an identity only after a trusted authentication step verified it.

        Args:
            reviewer_id: Stable human identifier from the identity provider.
            provider: Name of the provider that authenticated the human.

        Raises:
            ValueError: If either identity field is blank.
        """
        if not reviewer_id.strip() or not provider.strip():
            raise ValueError("A verified reviewer requires an ID and provider.")
        return cls(reviewer_id.strip(), provider.strip(), True)

    def as_audit_fields(self) -> dict[str, str | bool]:
        """Return only non-secret attribution fields for an audit artifact."""
        return {
            "reviewer_id": self.reviewer_id,
            "reviewer_provider": self.provider,
            "reviewer_verified": self.verified,
        }
