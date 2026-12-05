# Test fixtures: source and terms

**Source.** Except where noted below, these files are answers of the
statistics API of the Bank for International Settlements (BIS)
(https://stats.bis.org/api/v1), saved on 5 December 2026:

- `dataflows.json`: `dataflow/BIS/all/latest?detail=allstubs` (SDMX-JSON),
  **trimmed** to six dataflows, without their links.
- `structure_cbpol.json`: `dataflow/BIS/WS_CBPOL/latest?references=descendants`,
  **trimmed**: links, descriptions, annotations and the agency scheme are
  removed; the concept scheme keeps only the concepts of the `WS_CBPOL` data
  structure; the reference-area code list is cut to seven codes, the unit
  list to six and the other code lists to at most eight codes.
- `available_cbpol.json`: `availableconstraint/BIS,WS_CBPOL/all`, and
  `available_key.json`: `availableconstraint/BIS,WS_CBPOL,1.0/M.US+GB`, with
  their links removed.
- `cbpol_monthly.csv` and `cbpol_monthly_codes.csv`: the monthly policy rates
  of the United States and the United Kingdom from 2026-07 (SDMX-CSV 2.0
  with and without labels), whole.
- `eer_attributes.csv`: the last monthly nominal broad effective exchange
  rates of the United States and the United Kingdom (`WS_EER`), whole.
- `no_data.xml` and `no_dataflow.xml`: two error answers, whole.

**Adapted files.** `cbpol_revised.csv` is `cbpol_monthly.csv` with one value
changed and one month added, to test revisions. `cbpol_mixed.csv` uses the
same layout with made-up daily, quarterly and annual rows, units and
multipliers; its values are not BIS statistics.

**Terms.** BIS statistics may be used without restriction provided that, if
they are reproduced, the BIS is cited as the source (Terms of permitted use
of BIS statistics, https://data.bis.org/help/legal, read 5 December 2026).
Source: Bank for International Settlements, Central bank policy rates
(WS_CBPOL) and Effective exchange rates (WS_EER), accessed 5 December 2026.
The files were trimmed or adapted as described above; the adapted files are
not official BIS statistics. They are not covered by the MIT License of the
code, and anyone reusing them must keep this credit.
