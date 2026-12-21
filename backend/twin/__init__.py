"""Site-plan information twin: a persistent, versioned state of one site, updated by
extraction, reviewer edits and re-submissions, with diff and what-if evaluation.

Scope statement: this is a *state-synchronised information twin* of the regulated
site-plan quantities. It has no sensor/IoT feed and no geometric simulation.
"""
from backend.twin.store import append_state, diff_states, get_history, get_state, list_twins, what_if

__all__ = ["append_state", "diff_states", "get_history", "get_state", "list_twins", "what_if"]
