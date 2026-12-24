---
name: spreadsheet-manipulation
description: "Workflow and pitfalls for manipulating .xlsx spreadsheets with openpyxl/pandas. Use for any Excel/spreadsheet manipulation task: explore-first data discovery, literal values over formulas, data_only reads of formula cells, key normalization (dates/numbers/text), target-range hygiene, and edge-case handling for totals, blanks, and multi-key lookups."
---

# Spreadsheet Manipulation Skill (xlsx)

## Overview

This skill guides agents in manipulating Excel (.xlsx) spreadsheets using Python.

**Primary libraries**: `openpyxl` (structure-preserving read/write), `pandas` (data transformation).
Never use any other third-party libraries.

---

## Delivery (read this first)

- **Edit in place, never rebuild.** Output = `shutil.copy(INPUT, OUTPUT)` then modify with openpyxl, or `load_workbook(INPUT)` → modify → `wb.save(OUTPUT)`. NEVER create a fresh `Workbook()` and NEVER deliver via `pandas.to_excel()`: both drop sheet names, extra sheets, and formulas, and the grader answers "worksheet not found" even when your values are correct. After saving, reload and assert `sheetnames` and the header rows match the input exactly.

- **Worked examples are the spec.** Cells already filled inside the answer range, and example/result sheets (`Output`, `Manual Result`, `Desired...`), show the exact rule, format, and order expected. Read them first, infer the rule, never overwrite them, and replay them as fixtures against your own output: before finishing, recompute EVERY pre-filled example cell with your own logic and assert equality — one mismatch means your rule is wrong, so re-derive it from the examples instead of preserving the examples and filling the rest with the broken rule.

---

## Common Workflow

- Inspect actual workbook data beyond the preview, including nearby rows/columns, sample outputs, formulas, labels, headers, and any reference/example sheets such as `Output`, `Manual Result`, or `Desired...` tabs.

2. **Write `solution.py`** with `INPUT_PATH` and `OUTPUT_PATH` defined at the top.

3. **Execute** `python solution.py` and verify the output file was created.

---

## Library Selection

```python
wb = openpyxl.load_workbook(INPUT_PATH)
wb_values = openpyxl.load_workbook(INPUT_PATH, data_only=True)
ws = wb["Sheet1"]
ws_values = wb_values["Sheet1"]
```

## When formulas are the question

3. **If you must write a formula string** (rare; only when live formulas are explicitly required): start it with `=`; modern functions need the `_xlfn.` prefix (e.g. `_xlfn.XLOOKUP`) or LibreOffice shows `#NAME?`; avoid array formulas (CSE) — rewrite them as per-row scalar logic; self-references and whole-column references that include the target cell itself produce `#VALUE!`.

---

## Mechanical ground truth

The grader compares against the MECHANICAL output of the reference formula or macro — not the "reasonable" output you would produce. Adjust your sense of correctness accordingly:

---

## solution.py Template

---

## Matching and Target Range Hygiene

- For time extraction or time-threshold logic, parse `datetime`, `time`, Excel serial/fractional times, and time-like strings into real Python `time`/`datetime` values. Write real time values with an Excel `number_format` such as `hh:mm:ss AM/PM`; do not write text substrings when the result should behave as a time.

- If the instruction includes formatting changes, apply them exactly after writing values and only to the requested cells/range. Use `openpyxl` styles for fills, alignment, fonts, borders, and number formats; convert hex colors to ARGB when needed, for example `#FFC000` → `FFFFC000`. For “format as text,” set `number_format = '@'` and write string values when the expected cell values are text.

- For filtered lists, summaries, and aggregations, first collect all source records/results in memory, preserving the required order, then write from the first output row and clear leftover cells below the new results in the target columns. When adding rows, copy style/alignment/number format from an existing template row when appropriate; when deleting rows, delete from bottom to top to avoid row-index shifts.

## Execution Pitfalls

---

## Robustness for Simple Fill Tasks

After writing, reload or inspect the saved workbook and verify that every requested/evaluated target cell contains a non-formula literal where a value is expected. If a target cell is still `None` unexpectedly, fix the script before finishing.

For lookup/category tasks, locate both the input rows and the lookup table by headers and nearby labels. Support exact keys, numeric-looking keys, and interval/range tables; then fill every destination row that has a driving input, not just the first visible example.

For multi-step macro/VBA-style requests, implement every stated operation in the workbook, not just the first deletion/filtering step. Re-read the numbered requirements before saving and verify later computed columns, totals, and derived fields as well as the obvious filtered rows.

For residual-balancing tasks, identify data rows separately from min/max constraint rows. Add positive residuals from unit 1 toward unit 5 without exceeding max values; subtract negative residuals from unit 5 toward unit 1 without going below min values; update only the unit cells in actual data rows.

For time-threshold rows, decide per row whether it is a normal data row or a summary row. Normal rows use the before/after threshold rule; summary rows should aggregate the computed normal-row results if the workbook labels or examples indicate a total.

If workbook cells contain arbitrary sample text that could be sensitive or trigger content filters, do not quote large raw cell contents in your response. Process them locally in Python with neutral variable names and output only the completed script/workbook changes.
