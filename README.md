# PerseusTSV

Greek, Latin, and English Perseus Digital Library editions simplified into
Tab Separated Value format, organized by CTS URN.

## Layout

```
data/<ns>/<group>/<work>/<urn>.tsv     # one TSV per edition
data_index.jsonl                       # {status, cts_urn, kind, lang,
                                       #  work_urn, label, xml_cnt, tsv_cnt} per line
tools/handlers.json                    # edge-case rules for the converters
tools/                                 # local-only tooling (no GitHub Actions)
```

TSV format: header row `ref<TAB>speaker<TAB>text`, then one row per cited
line or prose unit. `ref` follows the edition's CTS citation scheme
(`bk.line`, `bk.poem.line`, `bk.card`, ...); `speaker` is filled for drama.
Author and work are implied by the URN/filename and not repeated in rows.

```
