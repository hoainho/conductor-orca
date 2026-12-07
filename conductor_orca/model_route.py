"""Jev model_route decision (stub)."""
EXIT_ESCALATE = 4


class RouteRefused(Exception):
    pass


def route(*a, **k):
    raise NotImplementedError


def exit_code(result):
    raise NotImplementedError


def assert_jev_may_decide(name, policy):
    raise NotImplementedError
