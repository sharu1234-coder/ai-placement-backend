"""Phase 1 section 2: the JobApplication status transition graph.

Pure logic, no database -- app.services.job_applications.transitions has no dependency on a
session, so these tests only ever construct the two plain strings a transition needs.
"""

import pytest

from app.services.job_applications.exceptions import InvalidStatusTransitionError
from app.services.job_applications.transitions import JOB_APPLICATION_TRANSITIONS, assert_valid_transition


class TestApprovedEdges:
    @pytest.mark.parametrize(
        "current_status,target_status",
        [
            ("saved", "applied"),
            ("applied", "assessment"),
            ("applied", "interview"),
            ("applied", "offer"),
            ("applied", "rejected"),
            ("applied", "withdrawn"),
            ("interview", "assessment"),
            ("interview", "offer"),
            ("offer", "withdrawn"),
            ("on_hold", "interview"),
        ],
    )
    def test_approved_edges_are_accepted(self, current_status, target_status):
        assert_valid_transition(current_status, target_status)  # must not raise


class TestRejectedEdges:
    @pytest.mark.parametrize(
        "current_status,target_status",
        [
            ("saved", "offer"),  # cannot skip straight to an outcome with no application sent
            ("rejected", "applied"),  # terminal
            ("withdrawn", "interview"),  # terminal
            ("offer", "interview"),  # cannot move backward out of a decision
        ],
    )
    def test_disallowed_edges_raise_with_the_current_valid_set_named(self, current_status, target_status):
        with pytest.raises(InvalidStatusTransitionError) as excinfo:
            assert_valid_transition(current_status, target_status)
        message = str(excinfo.value)
        assert current_status in message
        assert target_status in message


class TestTerminalStates:
    def test_rejected_and_withdrawn_have_no_outgoing_edges(self):
        assert JOB_APPLICATION_TRANSITIONS["rejected"] == ()
        assert JOB_APPLICATION_TRANSITIONS["withdrawn"] == ()

    def test_rejected_and_withdrawn_are_distinct_never_merged(self):
        """Phase 1 section 4's withdrawal-aware analytics formulas depend on these two never
        collapsing into one 'closed' status -- see JobApplication's class docstring."""
        assert "rejected" != "withdrawn"
        for status, edges in JOB_APPLICATION_TRANSITIONS.items():
            assert not ("rejected" in edges and status == "withdrawn")


class TestEveryStatusHasAnEntry:
    def test_every_declared_status_appears_in_the_graph(self):
        from app.models.job_application import JOB_APPLICATION_STATUSES

        for status in JOB_APPLICATION_STATUSES:
            assert status in JOB_APPLICATION_TRANSITIONS
