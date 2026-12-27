"""Canonical role resolution (M5.1 Phase A).

Convergence is a **read-time redirect**, never a data rewrite. The reason is specific rather
than stylistic: eight foreign-key columns across seven tables reference `roles.id`, but the
reference that actually carries a student's history is not a foreign key at all --
`ReadinessSnapshot.role_family_key` is a `String(60)` holding the synthesized form `role:{id}`
(see `role_context.resolve_role_context`). No referential action reaches that column, so
renumbering or reassigning a role id would leave every FK perfectly consistent while silently
orphaning the student's entire evidence-coverage history. `career_strategy_targets` adds a
second hazard: its `UniqueConstraint(profile_id, role_id)` can be violated outright by merging
two roles a single profile already targets.

So a deprecated role keeps its id and its row forever, and `canonical_role_id` names the
survivor that reads are redirected to.
"""

from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.role import ROLE_STATUS_ACTIVE, ROLE_STATUS_DEPRECATED, ROLE_STATUS_NOT_A_ROLE, Role


def canonical_role(db: Session, role: Role) -> Role:
    """The role a given row redirects to, or the row itself when it is already canonical.

    Exactly one hop. Chains are not followed, and are prevented rather than handled: a
    canonical target must itself be canonical, which `assert_no_redirect_chains` verifies. A
    loop in this data would otherwise be an infinite redirect behind a student-facing screen.
    """
    if role.canonical_role_id is None or role.canonical_role_id == role.id:
        return role
    target = db.query(Role).filter(Role.id == role.canonical_role_id).first()
    return target if target is not None else role


def canonical_role_by_id(db: Session, role_id: int) -> Optional[Role]:
    """Resolve a (possibly deprecated) role id to the canonical role, or None if unknown."""
    role = db.query(Role).filter(Role.id == role_id).first()
    return None if role is None else canonical_role(db, role)


def is_selectable(role: Role) -> bool:
    """Whether a role should be offered to a student as a target.

    `not_a_role` rows -- a category and three industries that were seeded into this table by
    mistake -- are excluded. Deprecated duplicates are excluded too: the canonical role they
    redirect to is the one to offer.
    """
    return role.status == ROLE_STATUS_ACTIVE


def is_measurable(db: Session, role: Role) -> bool:
    """Whether this role has any weights to measure a student against.

    Deliberately asks the data rather than trusting a flag: a role is measurable exactly when
    its active weight version yields at least one row. Importing here rather than at module
    scope keeps role_identity free of a cycle through skill_graph.
    """
    from app.services import skill_graph

    if role.status == ROLE_STATUS_NOT_A_ROLE:
        return False
    target = canonical_role(db, role)
    return bool(skill_graph.get_versioned_role_skill_weights(db, target.id))


def selectable_roles(db: Session) -> List[Role]:
    return db.query(Role).filter(Role.status == ROLE_STATUS_ACTIVE).order_by(Role.name).all()


def deprecated_roles(db: Session) -> List[Role]:
    return db.query(Role).filter(Role.status == ROLE_STATUS_DEPRECATED).order_by(Role.name).all()


def role_for_family_key(db: Session, family_key: str) -> Optional[Role]:
    """The canonical role a Career Path family maps to.

    This is the bridge that closes the two-namespace split: Career Path keyed roles by
    `family_key` while Assessments, Roadmap and Placement Alarm keyed them by `roles.id`, and
    the two never spoke. Returns None for an unbound family and for every `custom:` key, which
    by construction has no catalog entry.
    """
    if not family_key:
        return None
    role = db.query(Role).filter(Role.family_key == family_key).first()
    return None if role is None else canonical_role(db, role)


def assert_no_redirect_chains(db: Session) -> None:
    """Raise if any deprecated role points at a row that is not itself canonical.

    Called by the migration tests rather than at runtime: the single-hop guarantee in
    `canonical_role` is only sound while the data satisfies it, so the invariant is checked
    where it can fail loudly instead of being defended on every read.
    """
    roles_by_id = {role.id: role for role in db.query(Role).all()}
    for role in roles_by_id.values():
        if role.canonical_role_id is None:
            continue
        if role.canonical_role_id == role.id:
            raise ValueError(f"Role {role.id} ({role.name!r}) redirects to itself")
        target = roles_by_id.get(role.canonical_role_id)
        if target is None:
            raise ValueError(
                f"Role {role.id} ({role.name!r}) redirects to missing role {role.canonical_role_id}"
            )
        if target.canonical_role_id is not None:
            raise ValueError(
                f"Role {role.id} ({role.name!r}) redirects to {target.id} ({target.name!r}), "
                "which is itself a redirect -- chains are not supported"
            )
