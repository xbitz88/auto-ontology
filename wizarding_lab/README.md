<!-- SPDX-License-Identifier: Apache-2.0 -->

# Wizarding Lab Ossie candidate adapter

This local CLI builds a review candidate. It does not call any API or database,
read credentials, extract archives, upload files, publish snapshots, or install
anything in Auto-Ontology. Its output is not approval to publish.

## Input from the pinned exporter

At NVIDIA Auto-Ontology revision `8c5066d7392326d2c603743773d98c3e24565cc1`,
Ossie export with `include_ontology: true` returns a ZIP containing
`semantic_model.yaml`, `ontology.yaml`, and `mapping.yaml`. Give the adapter
only the separately extracted `ontology.yaml` from an authorized, scoped export.
It checks the pinned converter's version (`0.2.0.dev0`), the exact document
`name`, and exact `ontology[].concept` labels with `type: EntityType`. Do not
substitute the ordinary semantic-model-only export, native Auto-Ontology YAML,
`mapping.yaml`, or an ontology with embedded mappings.

Sources: `auto_ontology/server/model_interchange/service.py`, its model
interchange tests, and the pinned [Apache converter](https://github.com/apache/ossie-converters/blob/cb4b46b97bcdb9f2685ef2f7023b9134a4426da2/nvidia/src/ossie_nvidia_auto_ontology/ontology.py).
The converter forms concept names from exported dataset names and may add
collision suffixes. The ontology has no stable Wizarding Lab IDs or concept
alias field. The separate semantic model can carry original spelling as
`ai_context.synonyms`; that is not a reviewed alias source. Concepts, names,
metadata and ordering from the export are not forwarded. Document name and
concept presence do not authenticate the source, and the candidate's revision
records the adapter's verified baseline, not a claim about who produced the
file. Reconcile renamed or missing concepts against each reviewed export; do
not auto-remap names. No actual Wizarding Lab export or vocabulary is checked in.

## Review manifest and output

Provide a separate UTF-8 JSON object with exactly `ontology` (the export's
case-sensitive document name) and `mappings` (1–256 entries). Each entry has
exactly `concept`, `id`, and `aliases`. Reviewers assign each stable ID and
explicitly approve each alias; the YAML only establishes that the corresponding
`EntityType` is present. Unlisted concepts are never emitted. Keep SQL,
identifiers for physical data sources, sample values, and generated text out of
the manifest; syntactic validation cannot tell whether an alias is appropriate.

- IDs are unique ASCII slugs, start with a letter, and match
  `[a-z][a-z0-9]*(?:-[a-z0-9]+)*` (at most 64 characters).
- An entry can have 0–16 aliases. Aliases contain 1–96 ASCII characters,
  with alphanumeric words separated by single spaces or hyphens. Spelling
  is kept; case-insensitive collisions within or across entries are rejected.
- Mappings with a duplicate, missing, renamed, or non-`EntityType` concept,
  or with an unexpected field, reject the entire candidate.
- The parser limits the ontology to 1 MiB, 24 YAML node levels and 40,000
  YAML nodes; the manifest is capped at 64 KiB. Both are read as UTF-8. YAML
  tags, graph references, merge keys, duplicate keys, and multi-document
  streams are rejected. JSON duplicate keys are also rejected.

Run from the checkout root with Python 3.12+ and PyYAML 6.0.3 in a separate
virtual environment. No Auto-Ontology dependencies or services are needed.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-deps PyYAML==6.0.3
.\.venv\Scripts\python.exe -B -m unittest discover -s wizarding_lab/tests -v
.\.venv\Scripts\python.exe -B -m wizarding_lab.ossie_candidate wizarding_lab/examples/ontology.yaml wizarding_lab/examples/manifest.json
```

Both example inputs are synthetic. The CLI writes UTF-8 JSON to stdout with
one final LF, sorted by ID and then by case-insensitive alias spelling. It
writes a fixed, non-echoing diagnostic to stderr and no JSON on input errors.
Use a byte-preserving capture mechanism for the result (PowerShell 5's `>`
re-encodes native stdout; e.g. use `cmd.exe` redirection instead). Example:

```json
{"schema_version":1,"upstream_revision":"8c5066d7392326d2c603743773d98c3e24565cc1","terms":[{"id":"archive-card","aliases":["Archive Card"]},{"id":"reading-pass","aliases":["Circulation Pass","Reading Pass"]}]}
```
