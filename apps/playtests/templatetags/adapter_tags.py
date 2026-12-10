"""Review filters contributed by registered adapters.

Each adapter module may name a ``template.Library`` module in ``TEMPLATE_LIBRARY``;
``{% load adapter_tags %}`` exposes their filters and tags under the module path
(with dots replaced by double underscores), followed by ``__<local name>``.
Adapter templates need no library in this app. Ambiguous namespaces fail loudly.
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
            contributed = {f"{path.replace('.', '__')}__{name}": value for name, value in getattr(source, kind).items()}
            clash = getattr(library, kind).keys() & contributed.keys()
            if clash:
                raise ImproperlyConfigured(f"Adapter template library {path} redefines {sorted(clash)}.")
            getattr(library, kind).update(contributed)
    return library


# Django discovers libraries before running system checks. Let E011 report a
# broken trusted plug-in instead of crashing template-library discovery first.
try:
    register = combined(adapter.template_library for adapter in ADAPTERS.values() if adapter.template_library)
except Exception:
    register = template.Library()
