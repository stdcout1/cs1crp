# `docs/dump/` — the deep-dive sections behind `HOW-TO-DUMP-CS1.md`

`docs/HOW-TO-DUMP-CS1.md` is the single narrative document for reading a `.crp`
(§9–§15 are the write-up proper). The files here are the same material in
standalone, long form, one file per subject, each pinned by a test file so the
numbers in the prose cannot drift from the bytes.

Read them in order. Sections 1–2 are the container and the payload header,
3–4 are what a declared type means and the two formats that use it, 5–7 are the
failure modes and one worked recovery each.

| # | file | what it pins |
|---|---|---|
| 1 | `01-container-walk.md` | the first 96 bytes field by field — magic `CRAP`, `uint16` version, no `fileLength`, the real entry-record order, and the wrong parse that follows from the stale spec |
| 2 | `02-payload-header.md` | `(bool isNull, string type, string name)` on a real mesh payload (183 header bytes, then 1738 vertices as an `int32`), that the name is on disk exactly once, and the desync caused by reading it twice |
| 3 | `03-value-dispatch.md` | `SerializeSingleObject`'s four branches — `System.Single` inline (107 header bytes for 4 value bytes), enums by underlying width, unknown `[Serializable]` classes in zero bytes — and exactly what breaks without `cs1types.json` (8 of 56 assets) |
| 4 | `04-two-serializers.md` | reflection stream (little-endian, per-field headers) versus `DataSerializer` (big-endian, shared tables, no header), with `implausible field count -2130772477` worked as a real wrong-reader failure in both directions |
| 5 | `05-backtracking.md` | `body._candidates`' priority order, what the exact-consumption oracle does and does not catch, and each failure mode with the measurement that produced it |
| 6 | `06-defeating-packages.md` | recovering a type the index gets wrong: reading the three symptom messages, extracting the type with `ilspycmd`, and adding an index entry or a `CUSTOM_LAYOUTS` row |
| 7 | `07-dds-flip.md` | why every `dds` texture is flipped vertically (and no `png` is), the wrong-faces symptom that proved it, and how to verify a dump has the flip |

Pinning tests, one file per group:

```
python -m pytest tests/test_dump_doc_a.py tests/test_dump_doc_b.py tests/test_dump_doc_c.py -q
```

* `tests/test_dump_doc_a.py` — sections 1 and 2
* `tests/test_dump_doc_b.py` — sections 3 and 4
* `tests/test_dump_doc_c.py` — sections 5, 6 and 7

The package-reading tests skip when the workshop `.crp` is absent; set
`CS1_CRP_DIR` to point at the folder holding `GO MP36 Classic 8-Car.crp`.
