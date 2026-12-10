"""Explicit adapter registry; wire input never controls Python imports."""
from importlib import import_module

ADAPTERS = {
    "awakening-1": ("The Awakening v1", ("alignment-1", "alignment-2")),
    # Same events, sequence rules and summary as v1; the action list adds scatter and silence.
    "awakening-2": ("The Awakening v2", ("alignment-3",)),
    "awakening-3": ("The Awakening v3", ("alignment-3", "alignment-4")),
    "awakening-4": ("The Awakening v4", ("alignment-5",)),
    "awakening-5": ("The Awakening v5", ("alignment-6",)),
    "awakening-6": ("The Awakening v6", ("alignment-7",)),
    "laneheroes-1": ("Lane Heroes v1", ("prototype-1",)),
}


def get_adapter(name):
    if name not in ADAPTERS:
        raise ValueError("unsupported_version")
    return import_module("apps.playtests.adapters." + {"awakening-1": "awakening", "awakening-2": "awakening", "awakening-3": "awakening3", "awakening-4": "awakening4", "awakening-5": "awakening5", "awakening-6": "awakening6", "laneheroes-1": "laneheroes"}[name])
