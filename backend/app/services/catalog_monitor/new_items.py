"""Marketplace-specific product discovery and editable columns for new listings.

Scan caches intentionally omit attributes. A listing needs the current, seller-specific
schema. Amazon's validation preview remains authoritative for conditional rules.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from app.services.catalog_monitor.changes import LANGUAGE_TAG_BY_MARKETPLACE

TYPE_CODE = re.compile(r"[A-Z0-9_]{1,100}")
_AUTO = {"language_tag", "marketplace_id"}


def discover_types(client, marketplace_id: str, query: str) -> list[dict]:
    locale = LANGUAGE_TAG_BY_MARKETPLACE.get(marketplace_id, "DEFAULT")
    query = " ".join(query.split())
    if not query:
        return []
    pasta = locale == "it_IT" and query.casefold() in {"pasta", "pasta senza glutine", "pasta senzaglutine"}
    terms = [query]
    if pasta:
        # Amazon IT only suggests NOODLE for the dietary qualifier. Its
        # broader search returns PASTA_AND_NOODLES as well as pasta makers.
        terms = ["pasta", query.casefold(), "alimentari", "grocery"]
    for term in dict.fromkeys(terms):
        matches = {}
        for result in client.search_product_types(term, locale):
            code = result.get("name", "")
            if not TYPE_CODE.fullmatch(code) or code == "PRODUCT":
                continue
            if result.get("marketplaceIds") and marketplace_id not in result["marketplaceIds"]:
                continue
            label = result.get("displayName") or code.replace("_", " ").title()
            if code == "PASTA_AND_NOODLES" and locale == "it_IT" and label == code:
                label = "Pasta e noodles"
            if pasta:
                words = set(re.findall(r"[a-z]+", f"{code} {label}".lower()))
                if not words.intersection({"pasta", "grocery", "noodle", "noodles", "food", "alimentari"}):
                    continue
                if words.intersection({"maker", "machine", "macchina", "tools", "dispenser", "bowl",
                                       "pet", "dog", "cat", "pastaio", "sauce", "utensil", "container",
                                       "pentola", "colander", "strainer", "roller", "kitchen", "cooker"}):
                    continue
            matches[code] = {"code": code, "label": label}
        if matches:
            return sorted(matches.values(), key=lambda row: (
                "PASTA" not in row["code"], row["label"]
            ))[:20]
    return []


@dataclass(frozen=True)
class Column:
    name: str
    title: str
    kind: str
    choices: tuple[str, ...]
    mandatory: bool
    default: str = ""

    def parse(self, value: str):
        if self.choices and value not in self.choices:
            raise ValueError(f"{self.name} non ammesso. Vedi il foglio Campi")
        try:
            if self.kind == "number":
                number = float(value.replace(",", "."))
                if not math.isfinite(number):
                    raise ValueError
                return number
            if self.kind == "integer":
                return int(value)
            if self.kind == "boolean":
                return {"true": True, "false": False, "si": True, "sì": True, "no": False}[value.casefold()]
            if self.kind in ("object", "array"):
                parsed = json.loads(value)
                if not isinstance(parsed, dict if self.kind == "object" else list):
                    raise ValueError
                return parsed
            return value
        except (KeyError, ValueError):
            raise ValueError(f"{self.name} richiede un valore di tipo {self.kind}") from None


@dataclass
class ListingDefinition:
    required: list[str]
    columns: dict[str, Column]
    language_fields: set[str]
    marketplace_fields: set[str]

    def validate(self, attributes: dict, marketplace_id: str) -> tuple[dict, list[str]]:
        errors = [f"attributo obbligatorio mancante: {name}" for name in self.required if name not in attributes]
        wrapped = {}
        for name, value in attributes.items():
            cells = {f"{name}.{key}": v for key, v in value.items()} if isinstance(value, dict) else {name: value}
            item = {}
            for key, text in cells.items():
                if key not in self.columns or not isinstance(text, str):
                    errors.append(f"{key} non previsto dal modello")
                    continue
                try:
                    item[key.split(".", 1)[-1] if "." in key else "value"] = self.columns[key].parse(text)
                except ValueError as exc:
                    errors.append(str(exc))
            for col in self.columns.values():
                if col.mandatory and col.name.startswith(name + ".") and col.name not in cells:
                    errors.append(f"campo obbligatorio mancante: {col.name}")
            if name in self.language_fields:
                item["language_tag"] = LANGUAGE_TAG_BY_MARKETPLACE.get(marketplace_id, "it_IT")
            if name in self.marketplace_fields:
                item["marketplace_id"] = marketplace_id
            wrapped[name] = [item]
        return wrapped, errors


def listing_definition(schema: dict) -> ListingDefinition:
    """Map Amazon's array-of-objects attributes to Excel columns, preserving units and enums."""
    def resolve(node):
        ref = node.get("$ref", "")
        if ref.startswith("#/"):
            target = schema
            for key in ref[2:].split("/"):
                target = target.get(key, {})
            return {**target, **node}
        return node

    required = list(dict.fromkeys(schema.get("required", [])))
    props = schema.get("properties") or {}
    if not props or any(name not in props for name in required):
        raise ValueError("Incomplete product type schema")
    columns = {}
    language_fields, marketplace_fields = set(), set()
    for name in dict.fromkeys(required + list(props)):
        prop = resolve(props[name])
        item = resolve(prop.get("items") or {})
        members = item.get("properties") or {}
        if "language_tag" in members or not members:
            language_fields.add(name)
        if "marketplace_id" in members or not members:
            marketplace_fields.add(name)
        fields = {k: v for k, v in members.items() if k not in _AUTO} or {"value": item}
        for key, field in fields.items():
            field = resolve(field)
            header = name if len(fields) == 1 and key == "value" else f"{name}.{key}"
            choices = tuple(map(str, field.get("enum", [])))
            kind = field.get("type", "string")
            if not isinstance(kind, str):
                kind = "string"
            columns[header] = Column(
                header, field.get("title") or prop.get("title") or name, kind, choices,
                key in item.get("required", []) or len(fields) == 1, str(field.get("default", "")),
            )
    return ListingDefinition(required, columns, language_fields, marketplace_fields)


def fetch_listing_definition(client, marketplace_id: str, code: str, seller_id: str | None):
    if not TYPE_CODE.fullmatch(code):
        raise ValueError("Expected an Amazon product type code")
    definition = client.get_product_type_definition(
        code, seller_id=seller_id, locale=LANGUAGE_TAG_BY_MARKETPLACE.get(marketplace_id, "DEFAULT")
    )
    if definition.get("productType", code) != code:
        raise ValueError("Unexpected product type")
    url = definition["schema"]["link"]["resource"]
    return listing_definition(client.fetch_json_schema(url))
