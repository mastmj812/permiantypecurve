# Per-stream well membership on an anduin type curve

Design for review. Draft of 2026-12-28, revised the same day after Michael's decisions (section 14: all four are settled). No code has been written.

## 1. The problem

A type curve in anduin has one well list (`included_api10s`). Every well on it feeds all three streams.

That is wrong for water. Most Texas public water is not measured:

- much of it is a fixed water / oil ratio from a filing (sql/41, `calculated`);
- some is a fixed multiple of gas, about 0.970 x gas (sql/41 v2, `calculated` with basis `gas`, live 2026-12-25);
- a small number of wells made a normal well's water and almost no oil (above 15 total water / total oil over months 1-24).

BOX and the deal-intake screen already leave those wells out of water and keep them for oil and gas. A manual type curve in anduin cannot. The engineer's choices today are:

| Choice today | What it costs |
|---|---|
| Keep the well | Its vendor water goes into the water curve. |
| Remove the well | Its oil and gas are lost too. |
| Filter the selection by water source | Same as removing: the filter acts on the whole well. |
| Switch water to ratio mode | The ratio is fitted on the same wells as the oil, vendor water included. |

The one exception is a curve saved by deal-intake. It carries a separate water well list (`ratio_cohorts`, anduin #99). The Type Curve page keeps that list when it re-previews the curve, but has no way to create or edit one.

## 2. What the design does

Each well on a curve gets a yes / no per stream for gas and water. Oil is always yes: oil decides who is in the cohort. A curve can also hold wells that are used for water only (or gas only) and are not in the oil cohort.

Two terms used below:

- **Stream members**: the wells that feed a stream. For water: the cohort wells not switched off for water, plus the water-only wells.
- **Water-only well**: a well outside the oil cohort that the engineer added for its measured water.

## 3. How a curve is computed today (what the design has to fit)

Read from the code on anduin `main` at `06acb20`:

1. `_compute` (`backend/app/api/type_curves.py`) loads every cohort well's forecast for all three streams (`load_wells_with_forecast`).
2. The aggregator (`boxfit.tc.aggregate`) builds P10 to P90 and the mean per month, per stream. It already accepts a missing value for one stream of one well, and it already counts wells per stream per month.
3. Under `peak_ramp` alignment, each stream is anchored on the cohort-median peak month of that stream (`cohort_ramp_anchors`). The same anchors must go to both loaders (domain rule 5).
4. An Arps fit is made on each stream's P50.
5. A ratio-mode stream replaces its fit with a ratio to cumulative oil. With a separate ratio cohort, the ratio is fitted on that cohort's own oil and own water, then applied to the curve's oil (`_ratio_on_cohort`).

Point 2 matters: the aggregator needs no change. `boxfit` is also installed in engineering_db at a pinned commit for BOX and deal-intake, so leaving it alone keeps this an anduin-only change.

## 4. Storage

One new JSONB column on `type_curves`, `stream_membership`, default `{}`. One alembic migration (next number 0041). Shape:

```json
{
  "water": {
    "excluded": { "4230112345": { "code": "water_calculated", "note": null, "at": "2026-12-28T15:00:00Z" } },
    "extra":    { "3002554321": { "at": "2026-12-28T15:02:00Z" } }
  },
  "gas": { "excluded": {}, "extra": {} }
}
```

- `{}` means every cohort well feeds every stream. Every existing curve reads this way and computes exactly as it does now.
- `excluded` keys must be in `included_api10s`. `extra` keys must not be.
- Reason codes for an exclusion, chosen by the engineer: `water_calculated`, `water_gas_tied`, `water_oil_ratio_high`, `water_indeterminate`, `other` (with a note). They are stored so the build-up and the drop can say why.
- Oil is not a key. A request that names oil is refused with a 400.

Why a column and not a new table: the curve's other curated state (`forecast_overrides`, `risk_multipliers`, `provenance`) is JSONB on the same row, and the loss-path rules in section 8 are easiest to keep when membership travels with the row.

## 5. Computation

### 5.1 Arps-mode stream with exclusions

- The loader returns no values for an excluded stream of a well. The aggregator then leaves that well out of that stream's percentiles, mean and well count, and keeps it for the others.
- The stream's peak anchor is the median over that stream's members only. Both loaders get the same per-stream member lists, so the forecast bands and the observed overlay stay aligned (rule 5).
- The stream's Arps fit is on the P50 of its members. Its fit bounds are unchanged (water Di cap 12.0 / yr nominal).

### 5.2 Ratio-mode stream with exclusions or water-only wells

The ratio must be fitted on oil and water from the same wells. If water came from the measured wells and oil from the whole cohort, the ratio would be biased low. So:

- When a ratio-mode stream has any exclusion or any water-only well, its members become the ratio cohort, and the existing `_ratio_on_cohort` path does the fit. This is the path deal-intake curves already use.
- With no exclusions and no extras, the fit is the existing `build_ratio_fitted` on the curve's own cohort, unchanged.

### 5.3 Water-only wells need ratio mode

A water-only well is not in the oil cohort, so its per-foot water has no matching oil in the curve. Mixing its water rate straight into an Arps water curve would put water from a different rock volume beside the cohort's oil with nothing tying them together.

Rule (decided, Michael 2026-12-28): water-only wells are allowed only when the stream is in ratio mode. Adding one while water is Arps is refused with a message saying to switch water to ratio first. This is the same method as BOX (D107): learn the ratio where water is measured, apply it to this curve's oil.

### 5.4 Minimum wells

- Ratio mode keeps the existing floor: at least 3 members with forecasts and production, or a 422.
- Arps mode gets the same floor of 3 members for a stream with exclusions. Below it the compute is refused, and the message names the stream and the count. No silent fall-back to the full cohort.

### 5.5 What does not change

- Oil: nothing.
- A curve with `stream_membership = {}`: identical output. The real-well baselines and the money test (P50 oil EUR per 1,000 ft, 60,959.3 bbl) do not move, because they pin oil and carry no membership.
- Per-well overrides, risking, the build-up waterfall, the EUR integration paths.
- No economics anywhere.

## 6. One representation, not two

`ratio_cohorts` (the request field and the saved `series.ratio_cohorts`) and the new column would describe the same thing for a ratio-mode stream. Two stored copies will drift. Proposed:

- **`stream_membership` is the only stored input.**
- A request that sends `ratio_cohorts` (deal-intake's handoff) is translated on the way in: cohort wells not in the list become `excluded` with code `other` and note `ratio cohort`; listed wells outside the cohort become `extra`.
- `series.ratio_cohorts` and `fitted.ratio_cohort` stay as written output, the record of what the fit actually used. The Blue Ox drop reads `fitted.ratio_cohort` today and keeps doing so.
- Existing deal-intake curves: the migration fills `stream_membership` from their saved `series.ratio_cohorts`, so they open with the same water members and reaggregate to the same numbers. This is checked curve by curve before and after (section 10).

deal-intake's handoff code does not have to change. `DEFAULT_FILTER_SPEC` is not touched, so its mirror in `dealintake/handoff.py` is not either.

## 7. Defaults: manual only (decided)

**Decision (Michael, 2026-12-28): manual only.** Nothing switches off unless the engineer does it, one well at a time or on a set of wells they select.

- The water-source convention of record from 2026-08-17 stands: "flag only; nothing is auto-excluded from any fit or cohort."
- There is no rule button and no automatic default. A new curve starts with every cohort well feeding every stream, as today.
- "In bulk" means the engineer picks the wells: tick rows on the wells page, or sort / filter the table by water label and select what is shown, then press "Water off" or "Water on". The tool applies the switch to exactly the selected rows and nothing else.
- Each switch records a reason. For a bulk action the engineer picks one reason for the set; the tool does not infer it from the label.
- Existing curves are never changed by the release.

What this removes from the earlier draft: the one-click "measured wells only" rule, its API endpoint, and the questions about which labels the rule would switch off and whether it follows BOX's New Mexico rule.

**The cap at 15 becomes information, not a rule (column decided, Michael 2026-12-28).** anduin syncs only `water_source` from `curated.water_data_quality`. A gas-tied well already reads `calculated` (sql/41 v2), so the badge shows it. A well above 15 total water / total oil is not a label, and the matview does not hold that number (it holds the mean and median of the monthly ratio, not the ratio of totals). To let the engineer see it when deciding, the wells page gets a "water / oil, months 1-24" column. Two ways to feed it were considered:

1. Add `wor_total_24` to the warehouse matview (a warehouse change: new numbered SQL, apply, verify live), then sync it to anduin.
2. Compute it in anduin from its own monthly production.

Decided: way 1, so BOX, deal-intake and anduin show one number. The definition must match BOX's `wor_total` exactly (`box/water11.wor_stats`): total water over total oil across months 1-24 on production, counting only months with oil > 0 and water > 0. It is step 0 in section 13 and follows the `warehouse-change` routine; the live apply is its own explicit go. The switches do not depend on it, so steps 1 and 2 are not blocked if step 0 lands later.

## 8. What happens to membership on each path

The manual lists three ways per-well overrides have been lost. Membership follows the same rules, stated here so none is silent.

| Path | Rule |
|---|---|
| Save as new version | The child inherits the parent's `stream_membership`. `excluded` is pruned to the child's cohort. `extra` wells that are now in the child's cohort are dropped from `extra`. The child's series is computed with the inherited membership, so the record and the numbers match. |
| Remove a well from the cohort | Its `excluded` entry is pruned. The removal is written to the build-up provenance as today. |
| Re-add a well | It comes back with every stream on. Its earlier stream exclusion is not restored. The page says so at the moment of re-adding, because this is the same class as the known override loss. |
| Reaggregate | Reads the column. Never resets it. |
| Edit membership | Marks the curve stale, like a cohort edit. The series changes only on reaggregate. |
| Switch a stream from ratio to Arps | Refused while the stream has water-only wells (section 5.3), with a message. Exclusions are kept. |
| Global refit of a well | Unchanged from today: the curve is not marked stale. That existing gap is not widened and not fixed here. |
| Delete a per-well override on an excluded stream | Allowed. The exclusion stays. |

One note on the manual itself: it still lists "Save as new version never copies `forecast_overrides`" as a loss path. The code on `main` now inherits them (`_inherit_overrides`, pruned to the new cohort). I read the code, I did not run it. If you agree, that line in `CLAUDE.md` should be corrected when this work lands.

## 9. What the engineer sees

### 9.1 Type curve wells page

- Each well row gets two small switches, G and W, beside its existing water-source badge. Off is shown struck through, with the reason on hover.
- Row tick-boxes and a bulk bar acting on the ticked rows only: "Water off", "Water on", "Gas off", "Gas on", with one reason for the set. The table sorts and filters by water label so a set is quick to pick. No button chooses wells for the engineer (section 7).
- If the warehouse column is added: "water / oil, months 1-24" per well, for information.
- A count line per stream: "Water: 14 of 31 cohort wells + 6 water-only".
- A separate short table of water-only wells, with distance from the cohort and state, and a remove button.

### 9.2 Type curve page

- The existing water-composition chip changes from "N measured / N calculated" of the cohort to "used: N measured; switched off: N calculated, N other".
- The water chart's well-count ribbon already comes from the observed data per stream, so it will show the smaller count with no extra work.
- The Arps / Ratio switch explains the refusal in 5.3 in place.

### 9.3 Adding water-only wells

First release: from the map, with the water-source filter set to measured, lasso wells and choose "Add as water-only to curve...". Bench and lateral rules are the engineer's judgement here, as with any manual cohort.

Later, if wanted: a "suggest" button that proposes measured-water wells by BOX's ladder (same bench, 5 to 20 mi, then 30 / 40 / 50 mi until 10 are found). That would need BOX's selection code or a warehouse function, so it is out of the first release.

### 9.4 Map

Water-only wells of the open curve draw in their own colour, so the picture you asked about in erebor cannot arise here: the map shows which wells feed which stream.

## 10. Exports and the Blue Ox contract

- **Curve drop.** Ratio water already declares itself as `zone_water_basis[<zone>]`, built from `fitted.ratio_cohort`. That keeps working. For Arps water with exclusions, the same key would carry a sentence such as "Arps on 14 of 31 cohort wells (measured water only)". The key name does not change; only a value that was empty gains text. That still goes in the amendments ledger in the same commit, and Steven should be told before the first drop that carries it.
- **Build-up roster.** Two new columns per well: "gas used" and "water used", with the reason where off. Water-only wells get their own short section. The waterfall is unchanged: stream switches are not culls, the well is still in the cohort.
- **Dossier and slide.** The per-stream well count is stated beside each stream's parameters.
- **CSV export.** The metadata file gains the per-stream member counts and the exclusion list.

## 11. API

- `PATCH /type-curves/{id}/stream-membership` with `{stream, exclude: [...], include: [...], add_extra: [...], remove_extra: [...], reason}`. Validates against section 4, marks the curve stale.
- `compute`, `save` and `versions` accept an optional `stream_membership` so a preview can show the effect before saving.
- `GET /type-curves/{id}/wells` returns each well's per-stream switch and the water-only wells.
- `ratio_cohorts` stays accepted on requests and is translated (section 6).

## 12. Tests that would prove it

1. A curve with `{}` membership computes byte-identical series to today (run on the real-well baselines).
2. Excluding a well's water changes water only: oil and gas series, fits and EUR identical before and after.
3. Peak anchor for water is the median over water members; both loaders receive the same anchors.
4. Ratio water with exclusions equals `_ratio_on_cohort` on the member list.
5. A ratio cohort sent by request round-trips: translate in, compute, and `fitted.ratio_cohort` names the same wells and count.
6. Migration: every existing curve with a saved ratio cohort reaggregates to the same water fit after the backfill.
7. Each row of the table in section 8, one test per row.
8. Water-only well refused in Arps mode; ratio-to-Arps switch refused while water-only wells exist.
9. Fewer than 3 members: refused, message names stream and count.
10. Export: `zone_water_basis` text for both modes; roster columns present; `_validate` and the pre-send sweep pass.

Bar for the change: backend pytest green including baselines and the money test, ruff and mypy clean on touched files, frontend `tsc` strict and eslint clean, and a real curve exercised in the browser (tick the calculated-water wells, switch water off, reaggregate, export).

## 13. Suggested order of work

Each step is its own PR and can stop there. Step 0 is in engineering_db; steps 1 to 4 are in anduin. Warehouse first, applied and verified live, before anduin syncs the column.

| Step | Content | Visible result |
|---|---|---|
| 0 (warehouse) | `wor_total_24` on `curated.water_data_quality`, synced to anduin | The wells page can show each well's water / oil over months 1-24 |
| 1 | Column + migration + backfill from saved ratio cohorts; compute honours exclusions; API; tests 1-9 | Nothing changes in the UI; deal-intake curves unchanged; membership settable by API |
| 2 | Wells page switches, tick-box bulk bar, counts, chip | You can curate water and gas per well or per selected set |
| 3 | Water-only wells from the map; map colour | You can reach for measured water outside the oil cohort |
| 4 | Exports, ledger entry, note to Steven | A drop states which wells fed water |

## 14. Decisions

All settled by Michael on 2026-12-28:

1. **Default behaviour: manual only.** Nothing switches off unless the engineer does it, per well or on a set they select. See section 7.
2. **Gas switches are included from the start**, alongside water. Same mechanism, same storage, same tests.
3. **The water / oil column is added in the warehouse** (`wor_total_24` on `curated.water_data_quality`) and synced to anduin for display. Information only; it switches nothing.
4. **Water-only wells are refused while the stream is in Arps mode.** See section 5.3.

Closed by decision 1 (no rule exists to apply them): which labels a "measured only" rule would switch off, and whether it follows BOX's New Mexico rule.

One consequence of decision 2 to keep in view: a gas-only well follows the same rule as a water-only well. It is allowed only while gas is in ratio mode.

## 15. What I did not check

- I read the backend paths named above. I did not run anduin, so nothing here is confirmed by a live curve.
- The frontend sections are written from the component list and a skim of the two pages. The effort for the wells page could be larger than the table suggests.
- I did not read the Blue Ox gpkg writer (`blueox_gpkg.py`) for where the water basis lands in the v2 drop.
- I did not count how many saved curves carry a ratio cohort today (the backfill population).

## 16. Step 1 as built (2026-12-28)

Step 1 is code: `backend/app/type_curves/stream_membership.py` (the rules, pure), migration `0041_tc_stream_membership`, and the wiring in `backend/app/api/type_curves.py`. Nothing in the frontend changed. Where the build differs from, or sharpens, the sections above:

1. **A ratio-mode stream's bands stay the curve cohort's.** Sections 5.1 and 5.2 could be read as blanking switched-off wells from the bands in both modes. Built: blanked in Arps mode only. In ratio mode the published water (or gas) is the ratio fitted on the stream's members; the P10 to P90 bands and per-percentile fits remain the whole cohort's, exactly as for a saved ratio cohort today. Reason: many deal-intake curves have a water cohort that shares few or no wells with the oil cohort, and blanking would leave their water bands empty. Step 2 has to say this on the chart.
2. **Each stream block carries a `source`: `manual` or `ratio_cohort`.** A block translated from a `ratio_cohorts` request, or back-filled from a saved one, keeps the behaviour a ratio cohort has always had: it is a fixed well list (a well added to the cohort later does not join it), and it is dropped if the stream leaves ratio mode. A block an engineer edits becomes `manual`: it is never dropped silently, and a well added to the cohort feeds every stream. This is what lets the current frontend keep working unchanged against the new backend.
3. **A ratio cohort equal to the cohort is still stored** (an empty block with `source = ratio_cohort`), so the fit keeps reporting itself as a ratio cohort and the drop's `zone_water_basis` text keeps its well count.
4. **`series.stream_members`** is written on compute for any stream with a block: `{n_cohort, n_excluded, n_extra, n_members}`. Curves with nothing switched do not get the key.
5. **An explicit `ratio_cohorts` list never overwrites a manual block.** Same wells: the manual block and its reasons are kept. Different wells: 400.
6. **Safety net:** a curve whose column is empty but whose saved series names a ratio cohort is read as that cohort, so no reaggregate or version save can drop it.
7. **Reason codes on a stream switch are their own list** (section 4), separate from the build-up's cull codes: a switched well is still in the cohort and is not a cull.
8. **Not in step 1:** the build-up provenance does not yet record stream switches (it records cohort adds and removes, as before). That belongs with the roster columns in step 4.

### Evidence

- Backend suite: 816 passed. 26 new tests in `tests/test_stream_membership.py`.
- Migration run up and down on a scratch copy of the local `type_curves` table (214 curves): 63 curves with a saved ratio cohort back-filled, each with exactly its saved well list; 151 left `{}`; downgrade drops the column; the `series` and cohort of every curve unchanged.
- Recompute, main's code against this branch, read-only on the local database: 25 curves with nothing switched are identical in every value. The 63 ratio-cohort curves have identical oil; their water EUR agrees to 9e-16 relative (the member wells are summed in cohort order rather than list order, which moves the last bit of a floating-point mean).
- The first scratch run failed and rolled back: the migration id was 33 characters and `alembic_version.version_num` holds 32. The id was shortened and a test now pins the length.

## 17. Step 2 as built (2026-12-28)

- **Sync of the water / oil number.** `wells.wor_total_24` (migration `0042_wells_wor_total_24`), filled from `curated.water_data_quality.wor_total_24` by the well-header sync, returned on the workspace wells as `well_wor_total_24`. Display only: no filter, no index, nothing is switched by it. It is NULL until the next header sync runs.
- **Wells page** (`frontend/src/pages/TypeCurveWellsPage.tsx`, helpers in `frontend/src/type_curves/streamMembership.ts`):
  - a "Wells feeding each stream" section: one count line per stream ("Water: 14 of 31 cohort wells + 6 water-only"), the stream's mode, a note when the list came from a deal-intake handoff, a warning when an Arps stream is under 3 wells, and the stream-only wells as removable chips;
  - a tick box per row and for all rows shown; a bulk bar that acts on the ticked rows only (water off / on, gas off / on);
  - new sortable columns: water data (the provenance badge), water / oil 1-24, and a gas and a water on / off switch per well;
  - switching OFF asks for one reason for the set (water reasons for water; "other" with a required note for gas); switching ON needs none;
  - no button picks wells. Sorting by "water data" or "water / oil" and ticking is how a set is chosen.
- **The ratio-bands point from section 16.1** is stated under the QC chart when the stream shown has switched wells.
- **The water chip** on the QC chart now counts the wells that feed water.
- **Not built in step 2:** the Type Curve page itself is unchanged (its water chip still describes the whole cohort); adding stream-only wells from the map is step 3; exports are step 4.

## 18. Step 3 as built (2026-12-28)

- **Adding stream-only wells from the map.** In the curve's add-wells mode (wells page -> "add water-only wells from the map"), the bar now has "Add N as water-only" beside "Add N to TC". It acts on the staged wells that are outside the cohort and not already water-only. It is disabled, with the reason on hover, while water is in Arps mode (section 5.3). "Add N as gas-only" appears only when gas is in ratio mode. Nothing is pre-selected: the engineer stages the wells (set the map's water-data filter to "measured" to see candidates).
- **Map colours in add-wells mode.** The halo now shows the OPEN CURVE's wells rather than the active map cohort's: cohort wells sky-blue (the existing halo), water-only wells teal, gas-only wells orange. The bar carries the legend with counts. Filter-based layers, like the cohort halo.
- **Wells page.** The stream-only chips are replaced by a table: which stream the well feeds, header columns, water data badge, water / oil 1-24, miles from the nearest cohort well in map view (0 = the laterals cross in plan), and remove. A well with no oil forecast is badged "no forecast" (it does not count toward the ratio until forecast) and a button forecasts those wells, the same explicit step as for cohort wells. A well missing from the local wells table is badged "unknown well".
- **Backend.** `GET /type-curves/{id}/stream-only-wells` (read-only): headers, the forecast flag and the distance (PostGIS geography, stick to stick, surface point where a stick is missing; bound parameters).
- **Not built:** a "suggest" button that proposes measured-water wells by BOX's ladder (section 9.3, deferred by design). The Type Curve page's own water chip is still the whole cohort's.

## 19. Step 4 as built (2026-12-28)

What each export now says. A curve with nothing switched exports exactly as before in every case except the roster's three new trailing columns.

- **Build-up roster** (deal workbook sheet and per-curve CSV): three columns appended after the parent / child columns, `gas_used`, `water_used`, `stream_switch_reason`. Cohort wells read yes / no with the reason in words; culled wells are blank. Wells that feed one stream only are listed after the roster with the disposition "water only (outside the cohort; teaches the ratio)". A header line gives the count per switched stream. The waterfall is unchanged: a switch is not a cull.
- **Curve metadata** (deal workbook sheet and `metadata.csv`): on a curve with switched wells, per stream: the count, where the list came from (engineer or deal-intake handoff), the wells switched off with reasons, and the stream-only wells.
- **Blue Ox drop, both formats** (ledger §16):
  - **New optional manifest key `zone_stream_wells[<zone>]`**, declared only where an engineer switched wells by hand. Example: `water (Arps) fed by 10 of 12 cohort wells; off: 2 water tied to gas`. Reasons are counted by class; a free-text note is not repeated.
  - **Section 10 proposed reusing `zone_water_basis` for Arps water. Not done.** The ledger defines that key as "declared only on ratio-water zones", so its presence means ratio water; putting Arps text in it would change what the key means. `zone_water_basis` and the gpkg's `curve_catalog.water_basis` keep their present meaning and values.
  - **One correction to `zone_water_basis`:** when the water wells of a ratio-water zone have been edited by hand, the text no longer repeats the deal-intake stamp (source, reach, tier). It reads "WOR fitted on N wells chosen by the engineer; water tier not stated". Before this, an edited cohort would still have been declared "measured wells, 7.5 mi; tier VALIDATED".
  - A deal-intake curve whose handoff cohort is untouched declares nothing new and its `zone_water_basis` is unchanged.
- **Not built:** the dossier slides and the PowerPoint do not state per-stream well counts. The count sits in a narrow table cell there and needs a layout decision.

### Evidence

- Backend suite 826 passed (9 new export tests); no new mypy errors on the touched files.
- Read-only on the local database, all 214 curves: the drop's water-basis text is identical for every curve, no curve gains `zone_stream_wells` (none has been switched by hand), and no unswitched curve's metadata gains a line.
