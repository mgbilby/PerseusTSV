## Tooling (local-only; no GitHub Actions)

- `tools/converter.py` — the TEI→TSV conversion, shared by all scripts.
  The ARGumentum app consumes these TSVs verbatim (no client-side
  conversion). Edge-case rules (stripped
  elements, citation subtypes, hidden styles, entity overrides,
  strip_escaped_tags) live in
  `handlers.json` at the repo root, merged over built-in defaults.
  `strip_escaped_tags` lists tag names whose escaped forms (e.g.
  `&lt;hi&gt;`) are intentional editorial markup in the source text:
  they are removed from the converted text (and speaker) columns and
  therefore excluded from word counts.
- `tools/update.py` — incremental sync: keeps blobless clones of the
  canonical repos under `.upstream/`, uses `git diff --name-only` to find
  changed source XMLs, regenerates only affected works, rewrites a TSV
  only when its content changed, prunes TSVs whose source XML is gone,
  and rebuilds `data_index.jsonl`, preserving per-edition `xml_cnt`/
  `tsv_cnt` from the prior index unless the TSV was rewritten this run.
  First run does the full population.
  No GitHub API calls, no tufts.edu calls.
- `tools/validate.py` — structural QC (TSV shape, leaked
  markup/entities, ref ordering/duplicates, depth consistency) in two
  modes. Default mode samples N editions per corpus from the `.upstream/`
  clones, converts each with the current converter, and checks the fresh
  output (converter soundness); `--stratified` samples one edition per
  author with per-type minimums across drama/verse/prose; `--exclude`
  skips previously tested editions; `--save-source-prs` maintains
  `sourcePRcandidates.txt`, a list of editions whose canonical TEI-XML
  shows deficiencies worth correcting in the upstream PerseusDL repos.
  `--corpus` instead checks EVERY committed TSV under `data/` directly
  (no `.upstream/` access — fast and offline) and cross-checks
  `data_index.jsonl` against the disk: status=ingested iff a TSV exists,
  `grains_tsv` equals the actual data-row count, no TSV for status=skip
  rows. This is the publish gate for the committed corpus; exit 1 on any
  structural problem or index mismatch. `--exclude` (e.g.
  `--exclude tools/corpus_exclude.txt`) skips editions with known,
  upstream-owned deficiencies that are faithfully mirrored.
  `--prune-source-prs` re-verifies every `sourcePRcandidates.txt` entry
  against the current upstream XML (fresh conversion + refsDecl
  alignment + hierarchy consistency) and drops entries whose recorded
  issue no longer reproduces; unverifiable entries (source XML
  unavailable) are kept. Combine with `--dry-run` to report verdicts
  without rewriting the file.
- `tools/grain_count.py` — grain QC: counts the most granular citable
  units (<l n> lines, text-bearing <p> paragraphs) in each source XML and
  compares against its TSV data-row count, writing `grains_xml`/`grains_tsv`
  into `data_index.jsonl`; prints every edition per run.

- `tools/layer_count.py` — hierarchy QC: measures the source XML's true
  structural granularity (citable units — including numbered <lg> and
  non-numeric n labels like Intro — uncitable named divs, text-bearing
  <l> even unnumbered, numbered/chunked <p> as "paragraph"; unnumbered
  <lg> is metrical layout, undeclared in every refsDecl, and is
  transparent) against the maximum ref-component count in its TSV
  (prose-suffixed refs count one extra layer), writing `xml_layers`,
  `tsv_layers`, and `layer_names` (levels joined by "|", alternatives by
  "+") into `data_index.jsonl`; prints every edition per run. Also reads
  the <refsDecl> declared in the header (P5 cRefPattern by capture
  depth, P4 state units) and writes `refsdecl` = `aligned`/`unaligned`
  (empty when undeclared), summarizing each unaligned edition with its
  declared vs walked scheme; `--save-source-prs` appends the unaligned
  editions to `sourcePRcandidates.txt`. Editions that mix unit types at the same
  hierarchy depth get `layer_names` = `complex` and are elaborated one
  line per div-unit chain into `index/complex_layering.jsonl` with the
  ref range each chain covers (hierarchy, ref_start, ref_end, units) —
  the text is correct; its internal citation scheme is inconsistent.

- `tools/index_repair.py` — index repair: resolves committed
  conflict-marker blocks in `data_index.jsonl` (per-urn union, local
  side wins), normalizes `layer_names` with "+" to `complex`, and drops
  blank lines; idempotent, writes only when content changed. Run this
  if a `git pull` conflict on the index was ever committed with
  markers, or if a QC tool reports unparseable index lines.

- `tools/word_count.py` — word-token QC: counts tokens in each canonical
  TEI-XML edition and in the "text" column of its TSV derivative, writing
  `index/word_counts.csv` with columns `cts_urn,xml_cnt,tsv_cnt`, printing
  every edition's comparative counts, and writing `xml_cnt`/`tsv_cnt`
  into `data_index.jsonl`.

## Workflow

Population and updates run on a local clone and are pushed manually:

```bash
python3 tools/update.py                      # populate / incremental sync
python3 tools/update.py --check              # exit 1 if updates are pending
python3 tools/validate.py --corpus --exclude tools/corpus_exclude.txt   # full-corpus gate
python3 tools/validate.py --stratified       # sampled fresh-conversion QC
python3 tools/layer_count.py --stdout        # read-only; rerun without --stdout to write
python3 tools/grain_count.py --stdout        # read-only; rerun without --stdout to write
python3 tools/word_count.py
python3 tools/index_repair.py                # only if a QC tool reports bad index lines
