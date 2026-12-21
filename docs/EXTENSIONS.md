# Extension layer: decision support, standardisation, interchange, MIS, site twin

Everything here is **additive**. It annotates and records the output of the deterministic engine;
it cannot change a verdict. `EXTENSIONS_ENABLED=false` runs the API exactly as in the evaluated snapshot
(`699fb74`). `backend/compliance/`, `backend/spatial_reasoning/` and `backend/cv_extraction/` are untouched.
The only edits to existing files are: three hook calls in `backend/app/routes/analyze.py`, one router include in
`backend/app/main.py`, two settings in `backend/config.py`, and an autouse test fixture in `tests/conftest.py`
that keeps tests away from the real MIS database.

| Keyword | Package | What it does | Main endpoints (`/api`) |
|---|---|---|---|
| Decision support system | `backend/decision_support/` | Places every applicable rule result in a risk quadrant and builds a prioritised review queue | `GET /jobs/{id}/triage` |
| Standardisation | `backend/standards/` | Maps the 18 rule fields to IFC4 properties; JSON Schemas for rulesets and exchange documents | `GET /standards/field-map`; `python -m backend.standards.validate <rules.json>` |
| Product data interchange | `backend/interchange/` | Schema-validated JSON, IFC4 (site/building/storeys + property sets) and BCF 2.1 issues | `GET /jobs/{id}/export.json\|ifc\|bcf` |
| Management information systems | `backend/mis/` | Persistent SQLite register, audit trail, KPIs, CSV export. File names are stored only as a hash | `GET /mis/summary`, `/mis/submissions`, `/mis/export.csv`, `/jobs/{id}/audit` |
| Digital twin | `backend/twin/` | Versioned state of one site, diff between versions, what-if evaluation | `GET /twins`, `/twins/{id}`, `/twins/{id}/diff`; `POST /twins/{id}/whatif`, `/twins/{id}/attach/{job}` |

UI: `frontend/dashboard.html` (register summary, risk-quadrant matrix, confidence by field, site twins).

## Risk quadrants

| | lower decision risk | higher decision risk |
|---|---|---|
| **reliable** (PASS/FAIL) | Q1 verdict stands | Q2 verdict, confirm measurement |
| **unreliable** (review / conflict / insufficient) | Q3 quick check | Q4 expert review |

Decision risk is high when the observed value is within the scoring tolerance `max(0.15, 5 %)` of the threshold
(the S8 false-FAIL pattern) **or** the clause is in a high-consequence class. The class table
(`CONSEQUENCE_CLASS` in `quadrants.py`) is a *proposal* and must be confirmed by a domain expert. Quadrant
counts depend strongly on it, and many Q4 items are rules held back only because building height is missing.

## What the twin is and is not

An information twin of the regulated site-plan quantities. Each extraction, reviewer edit or re-submitted
drawing appends a version (skipped when the engine-visible content is unchanged); versions can be diffed and
exported as IFC; a what-if evaluates hypothetical edits with the same setter and engine as a real edit and
persists nothing. It has **no sensor/IoT feed, no geometry simulation and no automatic sync with an external
system**. Describe it that way in the paper.

## IFC scope

No 3D geometry is generated. Standard buildingSMART properties are used where one exists
(`Pset_SiteCommon.TotalArea|SiteCoverageRatio|FloorAreaRatio`, `Pset_BuildingCommon.NumberOfStoreys|OccupancyType`,
`Qto_BuildingBaseQuantities.FootprintArea|Height`); setbacks, road width and plot width/depth have no standard
property and use `Pset_BuildCheck`. **The property names must be verified against the target IFC schema release
before the mapping is described as conformant.** Coverage is converted from % to a ratio. LOW values are exported
with their confidence label so consumers can gate on it.

## Install and verify

```bash
pip install -r requirements-interchange.txt       # ifcopenshell, jsonschema (app still starts without them; extension endpoints are then off)
python -m pytest tests/test_ext_*.py
python -m backend.standards.validate data/runtime_rules/BBMP/rules.json
python experiments/extension_eval.py              # needs experiments/results/fresh/variants/* from run_all_variants.sh
```

`extension_eval.py` writes `extension_triage.csv`, `extension_interchange.csv` and `extension_summary.json`:
verdict invariance, triage counts per variant, schema validity and IFC round-trip fidelity on the saved plans.

## Geometric site twin (native CAD)

`backend/twin/geometry.py` adds a geometry-driven state to the twin. It is **additive**: it is not wired into the API,
the evaluated snapshot, or any verdict path, and nothing imports it unless you do.

**What it does.** From a native DXF that follows the Auto-DCR layer conventions (`_Plot`/`DCR_SPLOT`,
`_PropWork`/`DCR_PWORK`, `_MainRoad`/`DCR_MROAD`) it builds plot, proposed-work footprint and road polygons in metres,
classifies front/rear/left/right for four-sided plots whose front edge runs along the road (otherwise it refuses
rather than guessing), measures setbacks, coverage and dimensions from the polygons, cross-checks them against the
printed Auto-DCR values on the same sheet, builds a `NormalizedPlan`, and evaluates it with the unmodified rule engine.
Scenarios: shifting the footprint (`slack`: how far it can move before a rule newly FAILs) and one extra storey
(`plan_with_extra_floor`, assuming a 3.0 m storey and a full-footprint floor).

**What it is not.** It has no as-built survey data, no sensor feed and no georeference. It is a design-state twin with
geometry-driven what-if. Printed values come from the same drawing software, so agreement between geometry and printed
labels validates the extraction, not the drawing against the real site. The reviewer context (residential, development
area A) is assumed for experiments, not read from the drawing.

**Cross-check policy** (`build_plan(cross_check=...)`): `symmetric` marks a setback CONFLICTING when it differs from the
printed margin by more than max(0.15 m, 5 %); `none` ignores printed margins; `directional` (exploratory, not
validated) treats the printed margin as a declared minimum and flags only smaller drawn gaps. The printed margin is a
required minimum in some drawings and the margin provided in others, so the right policy is an open question.

**Known limitations.** Unit scale must be supplied: `$INSUNITS` is unreliable in the audited files (most declare inches
but are drawn in metres), so `experiments/dxf_triage.py` calibrates it against the printed plot area. The left/right
convention of the BBMP ruleset is undocumented; this module uses the viewer standing on the road looking into the plot.
Verdicts depend on which regulation a drawing was prepared under; the engine applies the 2003 bye-laws.

**Tools** (standard library + ezdxf + shapely; no pandas):

```bash
python experiments/dxf_triage.py site_plans/ --out triage_out          # tier every DXF (A/B/C/D/S), resumable
python experiments/cad_twin_eval.py --triage triage_out/triage.csv --dxf-dir site_plans --sample 8 --out cad_twin_out
python experiments/cad_vs_legacy.py --triage triage_out/triage.csv --dxf-dir site_plans \
       --files-from cad_twin_out/cad_twin_results.jsonl --out cad_vs_legacy.jsonl
python -m pytest tests/test_geometry_twin.py                           # synthetic DXF, needs no private drawings
```

Drawings and per-file outputs are not part of the repository (they carry applicant and property identifiers).

### Using the geometric twin on upload (opt-in)

Off by default. Set `GEOMETRIC_TWIN_ENABLED=true` (or `geometric_twin_enabled` in settings) and DXF uploads, single or
the DXF half of a PDF+DXF pair, are read by `backend/twin/runtime.py` before the existing extractor is considered:

- The drawing unit is resolved at upload time: calibrated against the printed plot area (HIGH), or fixed by plausibility
  alone (MEDIUM). Anything weaker, an ambiguous unit or a missing plot polygon, is refused, never guessed.
- On refusal the request silently uses the existing `DXFHybridExtractor`, and the job log says why. PDFs and images are
  never routed here.
- Setbacks use the `symmetric` cross-check against the printed margins: a disagreement beyond max(0.15 m, 5 %) becomes a
  CONFLICTING field and the affected rules return INSUFFICIENT_DATA rather than a verdict.
- The job's `fusion.mode` is `dxf_geometric_twin` (versus `dxf`), with the unit resolution under `fusion.geometric_twin`.
- Rule evaluation is unchanged, so verdicts still follow the 2003 ruleset. The measured improvement is in extraction
  quality, not in compliance accuracy.

`tests/test_geometric_twin_integration.py` covers the flag default, the opt-in path and the fall-back, using a synthetic DXF.
