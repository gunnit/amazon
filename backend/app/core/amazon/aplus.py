"""Summarize A+ documents visible for one ASIN in a marketplace."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable


def _has_field(node, name: str) -> bool:
    if isinstance(node, list):
        return any(_has_field(value, name) for value in node)
    if isinstance(node, dict):
        return any((key == name and bool(value)) or _has_field(value, name) for key, value in node.items())
    return False


def _module_content(node):
    if isinstance(node, list):
        return [_module_content(value) for value in node]
    if not isinstance(node, dict):
        return node
    normalized = {key: _module_content(value) for key, value in node.items()
                  if key != "decoratorSet" and value is not None}
    # Rich-text decorators carry their own offsets; their transport order has no meaning.
    if node.get("decoratorSet"):
        normalized["decoratorSet"] = sorted(node["decoratorSet"], key=lambda item: json.dumps(item, sort_keys=True))
    return normalized


def summarize_aplus_documents(documents: Iterable[dict], publish_record_count: int) -> dict:
    richest = []
    document_hashes = []
    module_total = 0
    for doc in documents:
        modules = doc.get("contentModuleList")
        if (not doc.get("locale") or not doc.get("contentType")
                or not isinstance(modules, list) or not modules):
            raise ValueError("Amazon did not return the requested A+ modules.")
        for module in modules:
            kind = module.get("contentModuleType") if isinstance(module, dict) else None
            if not isinstance(kind, str) or not kind:
                raise ValueError("Amazon returned incomplete A+ module content.")
            first, *rest = kind.lower().split("_")
            body = module.get(first + "".join(word.capitalize() for word in rest))
            if not isinstance(body, dict) or not body:
                raise ValueError("Amazon returned incomplete A+ module content.")
        # A republish can change editorial names and reference keys. Locale and
        # the order of modules, images and text runs affect the displayed page.
        body = [doc["locale"], doc["contentType"], doc.get("contentSubType"), _module_content(modules)]
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        document_hashes.append(hashlib.sha256(canonical.encode("utf-8")).hexdigest())
        module_total += len(modules)
        if len(modules) > len(richest):
            richest = modules
    return {
        "has_aplus_content": bool(document_hashes),
        "aplus_module_count": len(richest),
        "text_module_count": sum(_has_field(m, "textList") or _has_field(m, "value") for m in richest),
        "image_module_count": sum(_has_field(m, "uploadDestinationId") for m in richest),
        "comparison_module_count": sum("COMPARISON" in m["contentModuleType"] for m in richest),
        "publish_record_count": publish_record_count,
        "aplus_snapshot": {
            "fingerprint": hashlib.sha256("".join(sorted(document_hashes)).encode("ascii")).hexdigest(),
            "document_count": len(document_hashes),
            "module_count": module_total,
            "publish_record_count": publish_record_count,
        },
        "aplus_source": "aplus_content_api",
        "aplus_limitation": None if document_hashes else "No A+ publish record visible to this account for this ASIN.",
    }
