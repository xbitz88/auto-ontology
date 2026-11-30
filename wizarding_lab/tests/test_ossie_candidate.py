# SPDX-License-Identifier: Apache-2.0

import io
import json
import unittest
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from wizarding_lab import ossie_candidate as adapter

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
EXPECTED = {
    "schema_version": 1,
    "upstream_revision": "8c5066d7392326d2c603743773d98c3e24565cc1",
    "terms": [
        {"id": "archive-card", "aliases": ["Archive Card"]},
        {"id": "reading-pass", "aliases": ["Circulation Pass", "Reading Pass"]},
    ],
}


class OssieCandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ontology = Path("example-ontology.yaml")
        self.manifest = Path("example-manifest.json")
        self.source = (EXAMPLES / "ontology.yaml").read_text(encoding="utf-8")
        self.mapping = json.loads((EXAMPLES / "manifest.json").read_bytes())

    @contextmanager
    def inputs(
        self, source: str | bytes | None = None, manifest: bytes | None = None
    ) -> Iterator[None]:
        # Keep varied test inputs off disk, including on mirrored Windows drives.
        if source is None:
            source = self.source
        files = {
            self.ontology: source.encode("utf-8") if isinstance(source, str) else source,
            self.manifest: json.dumps(self.mapping).encode() if manifest is None else manifest,
        }

        def open_input(path: Path, mode: str) -> io.BytesIO:
            self.assertEqual("rb", mode)
            return io.BytesIO(files[path])

        with patch.object(Path, "open", autospec=True, side_effect=open_input):
            yield

    def build(
        self, source: str | bytes | None = None, manifest: bytes | None = None
    ) -> adapter.Candidate:
        with self.inputs(source, manifest):
            return adapter.build_candidate(self.ontology, self.manifest)

    def test_exact_candidate_for_standalone_ontology(self) -> None:
        self.assertEqual(
            EXPECTED,
            adapter.build_candidate(EXAMPLES / "ontology.yaml", EXAMPLES / "manifest.json"),
        )

    def test_export_metadata_is_not_evidence_for_an_alias(self) -> None:
        toggled = self.source.replace(
            "  description: Synthetic internal description",
            "  description: Pretend SQL, literals or database metadata\n"
            "  ai_context:\n"
            "    synonyms: [Unreviewed Alias]\n"
            "  source: pretend.schema.table\n"
            "  sql: ignored SQL\n"
            "  sample_values: [ignored literal]",
        )
        self.assertEqual(EXPECTED, self.build(toggled))

    def test_export_and_review_order_do_not_change_the_candidate_bytes(self) -> None:
        first = adapter.candidate_bytes(self.build())
        self.mapping["mappings"].reverse()
        for mapping in self.mapping["mappings"]:
            mapping["aliases"].reverse()
        header, *entities = self.source.split("\n- concept: ")
        reversed_source = "\n- concept: ".join([header, *(x.rstrip() for x in reversed(entities))])
        self.assertEqual(first, adapter.candidate_bytes(self.build(reversed_source)))
        self.assertTrue(first.endswith(b"\n"))
        self.assertNotIn(b"\r", first)

    def test_other_ossie_and_native_documents_are_not_accepted(self) -> None:
        for root in ("datasets: []", "concept_mappings: []", "semantic_layer: {}"):
            with self.subTest(root=root), self.assertRaises(adapter.CandidateError):
                self.build(f"version: 0.2.0.dev0\nname: reading_room_ontology\n{root}\n")
        with self.assertRaises(adapter.CandidateError):
            self.build(self.source + "ontology_mappings: []\n")

    def test_wrong_export_version_or_name_is_rejected(self) -> None:
        pairs = (("0.2.0.dev0", "0.2.0.dev1"), ("reading_room_ontology", "other"))
        for old, new in pairs:
            with self.subTest(new=new), self.assertRaises(adapter.CandidateError):
                self.build(self.source.replace(old, new, 1))

    def test_exact_label_and_type_required(self) -> None:
        for source in (
            self.source.replace("ReadingPass", "readingpass"),
            self.source.replace("EntityType", "ValueType", 1),
            self.source + "- concept: ReadingPass\n  type: EntityType\n",
        ):
            with self.subTest(source=source), self.assertRaises(adapter.CandidateError):
                self.build(source)

    def test_invalid_ids_rejected_without_normalization(self) -> None:
        for invalid in ("A", "two_words", "two--words", "a-", " a", "a\n", "éclair", "a" * 65):
            self.mapping["mappings"][0]["id"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(adapter.CandidateError):
                self.build()

    def test_bad_aliases_rejected(self) -> None:
        for invalid in ("", " leading space", "new\nline", "two  spaces", "'quoted'", "a" * 97, True):
            self.mapping["mappings"][0]["aliases"] = [invalid]
            with self.subTest(invalid=invalid), self.assertRaises(adapter.CandidateError):
                self.build()

    def test_conflicting_or_empty_review_sets_are_rejected(self) -> None:
        for key, value in (
            ("id", "archive-card"), ("concept", "ArchiveCard"),
            ("aliases", ["aRcHiVe CaRd"]), ("aliases", ["One", "ONE"]),
        ):
            self.mapping["mappings"][0] = {
                "id": "reading-pass", "concept": "ReadingPass", "aliases": ["Pass"],
            }
            self.mapping["mappings"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(adapter.CandidateError):
                self.build()
        self.mapping["mappings"] = []
        with self.assertRaises(adapter.CandidateError):
            self.build()

    def test_explicit_empty_aliases_are_allowed(self) -> None:
        self.mapping["mappings"][0]["aliases"] = []
        self.assertEqual([], self.build()["terms"][1]["aliases"])

    def test_manifest_rejects_non_schema_keys_and_duplicate_json_keys(self) -> None:
        dups = b'{"ontology":"loser","ontology":"reading_room_ontology","mappings":[]}'
        with self.assertRaisesRegex(adapter.CandidateError, "duplicate key"):
            self.build(manifest=dups)
        self.mapping["mappings"][0]["description"] = "not allowed"
        with self.assertRaises(adapter.CandidateError):
            self.build()

    def test_unsafe_or_ambiguous_yaml_is_rejected_even_in_ignored_metadata(self) -> None:
        for metadata in (
            "  bad: !!unrecognized harmless",
            "  bad: !!map [not a mapping]",
            "  bad: &unused_anchor found",
            "  bad: *undefined",
            "  bad: {one: 1, one: 2}",
            "  bad: {<<: {one: 1}}",
            "  bad: [1, 2",
        ):
            with self.subTest(metadata=metadata), self.assertRaises(adapter.CandidateError):
                self.build(self.source + metadata + "\n")
        with self.assertRaises(adapter.CandidateError):
            self.build(self.source + "---\nsecond: document\n")

    def test_byte_depth_and_node_limits_and_invalid_utf8(self) -> None:
        for source in (
            b"\xff",
            b"#" * (adapter.MAX_ONTOLOGY_BYTES + 1),
            self.source + "  deep: " + "[" * 40 + "0" + "]" * 40,
            self.source + "  flat: [" + "0," * (adapter.MAX_YAML_NODES + 1) + "]",
        ):
            with self.subTest(length=len(source)), self.assertRaises(adapter.CandidateError):
                self.build(source)
        with self.assertRaises(adapter.CandidateError):
            self.build(manifest=b" " * (adapter.MAX_MANIFEST_BYTES + 1))

    def test_cli_failure_writes_no_candidate_and_does_not_echo_input(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        source = self.source + "  marker: [private-sentinel\n"
        with self.inputs(source), redirect_stdout(stdout), redirect_stderr(stderr):
            result = adapter.main([str(self.ontology), str(self.manifest)])
        self.assertEqual(2, result)
        self.assertEqual("", stdout.getvalue())
        self.assertIn("invalid or unsupported YAML", stderr.getvalue())
        self.assertNotIn("private-sentinel", stderr.getvalue())
