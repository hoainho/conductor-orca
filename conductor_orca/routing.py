"""Rule-table model routing (stub)."""


class RouteError(Exception):
    pass


def default_route(task, rules):
    raise NotImplementedError


def family_of(selector, rules):
    raise NotImplementedError
