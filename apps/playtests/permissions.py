"""Lab authorization is independent of alumni eligibility and studio membership."""


def is_active_user(user):
    return bool(user and user.is_authenticated and user.is_active)


def is_operator(user):
    return bool(
        is_active_user(user)
        and user.is_staff
        and user.has_perm("playtests.manage_playtests")
    )


def can_review(user, project):
    if not is_active_user(user):
        return False
    return is_operator(user) or project.memberships.filter(
        user=user, is_active=True, role="reviewer"
    ).exists()
