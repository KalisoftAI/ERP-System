"""Single source of truth for weighing-machine grade normalization.

The Galaxy BS44 prints a short grade token on the packing slip. Only the
following aliases are accepted (case-insensitive, surrounding whitespace
trimmed)::

    HG | H | Hand          -> HAND    (\"Hand Grade\")
    MG | Machine          -> MACHINE (\"Machine Grade\")

Anything else - including an empty/null grade and the legacy tokens that used
to be guessed here (``Higher``, ``m/g``, ``machine grade`` in the product text)
- resolves to ``UNKNOWN`` and stays PENDING for manual review. An unknown grade
is NEVER assumed to be Hand Grade.

Callers must not implement their own mapping: use ``normalize_grade`` (or
``derive_grade_type`` in weighing_service, which delegates here) for ingestion,
Retry Sync, existing record reprocessing and automatic recalc detection alike.
The original machine value is never rewritten: it stays in the weighing
transaction's ``raw_payload`` and in ``ProductionRecord.grade``.
"""
from __future__ import annotations

from typing import Any

GRADE_HAND = "HAND"
GRADE_MACHINE = "MACHINE"
GRADE_UNKNOWN = "UNKNOWN"

GRADE_LABELS = {
    GRADE_HAND: "Hand Grade",
    GRADE_MACHINE: "Machine Grade",
    GRADE_UNKNOWN: "Manual Review – PENDING",
}

# Exact, exhaustive alias whitelist. Do not add aliases here.
_HAND_ALIASES = frozenset({"hg", "h", "hand"})
_MACHINE_ALIASES = frozenset({"mg", "machine"})


def normalize_grade(value: Any) -> str:
    """Return HAND / MACHINE / UNKNOWN for one machine-provided grade value.

    ``None``, blank, numeric (micron accidentally printed in the grade field)
    and unlisted aliases always return UNKNOWN so the record stays PENDING for
    manual review.
    """
    key = str(value or "").strip().casefold()
    if key in _HAND_ALIASES:
        return GRADE_HAND
    if key in _MACHINE_ALIASES:
        return GRADE_MACHINE
    return GRADE_UNKNOWN


def grade_label(grade_type: Any) -> str:
    """Operator-facing label used by recalculation previews."""
    return GRADE_LABELS.get(str(grade_type or "").upper(), GRADE_LABELS[GRADE_UNKNOWN])


def is_manual_review(grade_type: Any) -> bool:
    return str(grade_type or "").upper() != GRADE_HAND and str(grade_type or "").upper() != GRADE_MACHINE
