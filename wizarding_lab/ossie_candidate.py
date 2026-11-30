# SPDX-License-Identifier: Apache-2.0

"""Build a local candidate from a pinned Ossie export and a reviewed manifest."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, TypedDict

import yaml
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, ScalarNode

UPSTREAM_REVISION = "8c5066d7392326d2c603743773d98c3e24565cc1"
OSSIE_VERSION = "0.2.0.dev0"
MAX_ONTOLOGY_BYTES = 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MAX_YAML_DEPTH = 24
MAX_YAML_NODES = 40_000
MAX_MAPPINGS = 256
MAX_ALIASES = 16

# The pinned converter emits PascalCase concept names with optional _N suffixes.
_SOURCE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_STABLE_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_ALIAS = re.compile(r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*")


class CandidateError(ValueError):
    """An input cannot be used; messages never include file contents."""


class Term(TypedDict):
    id: str
    aliases: list[str]


class Candidate(TypedDict):
    schema_version: int
    upstream_revision: str
    terms: list[Term]


class _BoundedSafeLoader(yaml.SafeLoader):
    """Forbid YAML graph features and cap recursion before composing a node."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._depth = 0
        self._nodes = 0

    def compose_node(self, parent: Any, index: Any) -> yaml.Node:
        event = self.peek_event()
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None) is not None:
            raise CandidateError("YAML anchors and aliases are not supported")
        if getattr(event, "tag", None) is not None:
            raise CandidateError("explicit YAML tags are not supported")
        self._nodes += 1
        self._depth += 1
        if self._nodes > MAX_YAML_NODES or self._depth > MAX_YAML_DEPTH:
            raise CandidateError("YAML structure exceeds a parsing limit")
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def construct_mapping(self, node: yaml.Node, deep: bool = False) -> dict[str, Any]:
        # Check the raw keys before SafeLoader can apply merge keys or overwrite
        # a duplicate. The export uses ordinary string keys even in metadata.
        if not isinstance(node, MappingNode):
            raise CandidateError("expected a YAML mapping")
        keys: set[str] = set()
        for key, _ in node.value:
            if (
                not isinstance(key, ScalarNode)
                or key.tag != "tag:yaml.org,2002:str"
                or key.value == "<<"
            ):
                raise CandidateError("YAML keys must be strings and cannot merge")
            if key.value in keys:
                raise CandidateError("YAML contains a duplicate key")
            keys.add(key.value)
        return super().construct_mapping(node, deep=deep)


def _read_utf8(path: Path, limit: int, label: str) -> str:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise CandidateError(f"could not read {label}") from None
    if len(data) > limit:
        raise CandidateError(f"{label} exceeds the byte limit")
    try:
        return data.decode("utf-8")
    except UnicodeError:
        raise CandidateError(f"{label} must be UTF-8") from None


def _unique_json_keys(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise CandidateError("manifest contains a duplicate key")
        result[key] = value
    return result


def _has_name(value: Any) -> bool:
    return isinstance(value, str) and _SOURCE_NAME.fullmatch(value) is not None


def _read_ontology(path: Path, name: str) -> dict[str, bool]:
    text = _read_utf8(path, MAX_ONTOLOGY_BYTES, "ontology export")
    try:
        payload = yaml.load(text, Loader=_BoundedSafeLoader)
    except CandidateError:
        raise
    except (yaml.YAMLError, ValueError, OverflowError):
        raise CandidateError("invalid or unsupported YAML") from None

    required = {"version", "name", "ontology"}
    if not isinstance(payload, dict) or not (
        required <= payload.keys() <= required | {"description"}
    ):
        raise CandidateError("expected a standalone Ossie ontology document")
    if payload["version"] != OSSIE_VERSION:
        raise CandidateError("unsupported Ossie ontology version")
    if payload["name"] != name:
        raise CandidateError("ontology name does not match the manifest")
    if not isinstance(payload["ontology"], list):
        raise CandidateError("ontology must contain a list of concepts")

    components: dict[str, bool] = {}
    for entry in payload["ontology"]:
        if not isinstance(entry, dict) or not _has_name(entry.get("concept")):
            raise CandidateError("ontology contains an invalid concept label")
        concept = entry["concept"]
        if concept in components:
            raise CandidateError("ontology contains a duplicate concept label")
        components[concept] = entry.get("type") == "EntityType"
    return components


def _read_manifest(path: Path) -> tuple[str, list[dict[str, Any]]]:
    text = _read_utf8(path, MAX_MANIFEST_BYTES, "review manifest")
    try:
        doc = json.loads(text, object_pairs_hook=_unique_json_keys)
    except CandidateError:
        raise
    except (ValueError, RecursionError):
        raise CandidateError("invalid review manifest JSON") from None
    if not isinstance(doc, dict) or set(doc) != {"ontology", "mappings"}:
        raise CandidateError("manifest must contain exactly ontology and mappings")
    name, mappings = doc["ontology"], doc["mappings"]
    if not _has_name(name):
        raise CandidateError("manifest contains an invalid ontology name")
    if not isinstance(mappings, list) or not 1 <= len(mappings) <= MAX_MAPPINGS:
        raise CandidateError("manifest must contain between 1 and 256 mappings")
    return name, mappings


def build_candidate(ontology_path: Path, manifest_path: Path) -> Candidate:
    """Use YAML as presence evidence; emit only vocabulary from the manifest."""
    name, mappings = _read_manifest(manifest_path)
    components = _read_ontology(ontology_path, name)
    concept_names: set[str] = set()
    ids: set[str] = set()
    alias_keys: set[str] = set()
    terms: list[Term] = []
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {"concept", "id", "aliases"}:
            raise CandidateError("each mapping must contain exactly concept, id and aliases")
        concept, stable_id, aliases = mapping["concept"], mapping["id"], mapping["aliases"]
        if not _has_name(concept) or not components.get(concept):
            raise CandidateError("a reviewed EntityType concept is missing from the export")
        if concept in concept_names:
            raise CandidateError("manifest maps a concept more than once")
        concept_names.add(concept)
        if (
            not isinstance(stable_id, str)
            or len(stable_id) > 64
            or not _STABLE_ID.fullmatch(stable_id)
        ):
            raise CandidateError("stable IDs must be lowercase slugs of at most 64 characters")
        if stable_id in ids:
            raise CandidateError("manifest contains a duplicate stable ID")
        ids.add(stable_id)

        if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES:
            raise CandidateError("aliases must be a list of at most 16 approved phrases")
        for alias in aliases:
            if not isinstance(alias, str) or len(alias) > 96 or not _ALIAS.fullmatch(alias):
                raise CandidateError("each alias must be a short plain-text vocabulary phrase")
            alias_key = alias.casefold()
            if alias_key in alias_keys:
                raise CandidateError("manifest contains a case-insensitive alias collision")
            alias_keys.add(alias_key)
        terms.append({"id": stable_id, "aliases": sorted(aliases, key=str.casefold)})
    return {
        "schema_version": 1,
        "upstream_revision": UPSTREAM_REVISION,
        "terms": sorted(terms, key=lambda term: term["id"]),
    }


def candidate_bytes(candidate: Candidate) -> bytes:
    """Encode one deterministic compact JSON document with a final LF."""
    return (json.dumps(candidate, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ontology", type=Path, help="local standalone ontology.yaml")
    parser.add_argument("manifest", type=Path, help="local reviewed JSON manifest")
    args = parser.parse_args(argv)
    try:
        output = candidate_bytes(build_candidate(args.ontology, args.manifest))
    except CandidateError as exc:
        print(f"candidate rejected: {exc}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
