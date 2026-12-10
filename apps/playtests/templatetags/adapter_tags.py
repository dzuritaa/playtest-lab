"""Review filters contributed by registered adapters.

Each adapter module may name a ``template.Library`` module in ``TEMPLATE_LIBRARY``;
``{% load adapter_tags %}`` exposes the filters and tags of all of them, so adapter
templates need no library in this app. Duplicate names across libraries fail loudly.
"""

from importlib import import_module

from django import template
from django.core.exceptions import ImproperlyConfigured

from ..adapters import ADAPTERS


def combined(paths):
    library = template.Library()
    for path in sorted(set(paths)):
        source = import_module(path).register
        for kind in ("filters", "tags"):
            clash = getattr(library, kind).keys() & getattr(source, kind).keys()
            if clash:
                raise ImproperlyConfigured(f"Adapter template library {path} redefines {sorted(clash)}.")
            getattr(library, kind).update(getattr(source, kind))
    return library


register = combined(adapter.template_library for adapter in ADAPTERS.values() if adapter.template_library)
