"""Extraction schemas as data (S3, ADR-0004) -- the pure half.

An Extraction schema is a list of Fields an Invitee wants read out of
Reports. This module owns what a Field *is*: how one is parsed from a request
or a stored row (`field_from_mapping`), what makes a set of Fields valid
(`validate_fields`), which part of a Field changes what the model reads
(`definition_hash`), how a Field becomes the engine's `FieldSpec`
(`to_field_spec`), what changed between two versions (`diff_fields`), and how
the FDI standard v4.3 document becomes version 1 of the standard schema
(`compile_standard_schema`).

Pure (`fdi.core` law): no I/O, no clock, no RNG. Field ids for NEW user
Fields are minted by the caller; the standard schema's ids are derived from
its tags (uuid5), so re-importing a later standard version keeps each Field's
identity and therefore its cached reads.

Retrieval groups. The engine retrieves ONCE per group and asks the model for
every stale Field of the group in one call (the standard schema's
"retrieve-once, extract-many"). A Field names its group explicitly, or is
grouped automatically: by its statement when it has one (query
"<Statement> statement"), else on its own (query built from its own name,
meaning and aliases). An automatic group never depends on its SIBLINGS --
adding a Field to a schema must not change any other Field's definition hash,
or story 11 ("adding one Field re-extracts only that Field") would be false.

Split along its sections (Task 13 fix round 1), bodies verbatim:
`definitions` (types, limits, records), `parsing` (Field and group from/to
a mapping), `rules` (validate and review), `hashing` (groups, definition
hashes, engine specs), `diff` (version diff) and `standard` (the FDI
standard schema). Import from the file that defines a name; this package
re-exports nothing.
"""
