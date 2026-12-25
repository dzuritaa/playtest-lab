"""Lab authorization is independent of studio membership."""

REVIEW_ROLES = ("reviewer", "maintainer")


def is_active_user(user):
    return bool(user and user.is_authenticated and user.is_active)


def is_operator(user):
    return bool(is_active_user(user) and user.is_staff and user.has_perm("playtests.manage_playtests"))


def _has_role(user, project, roles):
    return project.memberships.filter(user=user, is_active=True, role__in=roles).exists()


def can_review(user, project):
    if not is_active_user(user):
        return False
    return is_operator(user) or _has_role(user, project, REVIEW_ROLES)


def can_configure(user, project):
    """Builds, rounds and round collection of one project. Games, memberships and purges stay operator-only."""
    if not is_active_user(user):
        return False
    return is_operator(user) or _has_role(user, project, ("maintainer",))
