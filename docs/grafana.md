# Grafana dashboard

Side-by-side comparison of CPT runs across two bench RHEL versions.

## Import

1. **Dashboards → New → Import**
2. Upload `grafana/dashboards/db-cpt-rhel-overview.json`
3. Point it at your PostgreSQL datasource (export UID is `dekgyz85doxdse`; remap if needed)
4. Import (overwrite if replacing an older board)

**Required pairing:** the updated dashboard queries the era-flag columns
(`bench_has_legacy_disk_iops_estimate` / `client_has_legacy_disk_iops_estimate`)
added to `db_cpt_rhel_runs_v` by this repo's view. Re-applying
`scripts/db_cpt_rhel_grafana_views.sql` is a **mandatory prerequisite** for
this dashboard version: against a database still running the previously
deployed view, the era-filtered panels fail with "column does not exist".
Apply the view before (or together with) importing the dashboard — the two
must be deployed as a pair:

```bash
psql -h HOST -U USER -d DATABASE -f scripts/db_cpt_rhel_grafana_views.sql
```

## Filters

| Filter | Role |
|--------|------|
| **Baseline RHEL** | Reference bench release (e.g. `9.0`) |
| **Compare RHEL** | Release under test (e.g. `9.7`) |
| **Virtual users** | Load level(s); **All** = one series per VU |
| **Hardware** | Cohort (`R650`, …) |
| **RHEL family** | `RHEL9`, `RHEL10`, … |

## What you see

| Section | Content |
|---------|---------|
| **Results over time** | NOPM, TPM, pass/fail vs time (per VU) |
| **Latest by VU** | Bar charts: newest run per VU per version |
| **SUT / client** | PCP CPU, memory, disk, net from archived runs |
| **Run history** | Full table including empty/`FAIL`/`PASS` results |

## Disk metrics unit cutover

Runs captured before the PCP disk-unit fix (#10) store legacy `avg_iops_estimated`
summary keys, and their `avg_disk_*_kbps` values were actually ops/s (mislabeled).
Post-fix runs emit real `avg_read_iops` / `avg_write_iops` / `avg_total_iops` (ops/s)
and true KB/s throughput from the `disk.*_bytes` counters, plus a
`schema_version` marker (2) in each monitoring summary block. Runs captured
without the `*_bytes` counters (count-only captures) emit `null` throughput
summary fields instead of zeros, and captures with no disk counters at all
emit `null` IOPS summary fields too, so the panels show no data rather than
fake zero traffic.

The view handles both eras:

- The IOPS view columns fall back to the legacy `*_iops_estimated` keys for
  pre-cutover rows only (relative comparisons stay usable; absolute values
  are divided-by-4 estimates). The fallback is gated on the absence of the
  `schema_version` marker: a schema-2 hybrid row (an old report re-processed
  with `--base-json` where the new capture lacks disk data) renders no data
  instead of the stale estimate.
- `bench_has_legacy_disk_iops_estimate` / `client_has_legacy_disk_iops_estimate`
  mark rows whose disk throughput/IOPS columns come from the pre-cutover units,
  so dashboards can annotate or filter them when mixing eras in one panel. The
  flags key on the absence of the `schema_version` marker — not merely on
  survival of the legacy `avg_iops_estimated` key, which re-processing an old
  report with `--base-json` preserves next to the real keys — so a
  re-processed post-cutover run is never mis-flagged as legacy. The shipped
  dashboard filters pre-cutover rows out of its IOPS and disk-throughput
  panels, so pre-cutover values never mix with post-fix ones; those
  era-filtered queries reference the new flag columns, so the dashboard and
  the view must be deployed together (see [Import](#import)).

### Era-heterogeneous view columns (ad-hoc and third-party queries)

The view keeps the pre-existing column names, so consumers that skip the
flags read unit-inconsistent data across the cutover. These exported columns
of `db_cpt_rhel_runs_v` are **unit-heterogeneous by row era**:

| Exported column | Pre-cutover rows (era flag `true`) | Post-cutover rows (era flag `false`) |
|-----------------|------------------------------------|--------------------------------------|
| `bench_disk_{read,write,total}_avg_kbps`, `client_disk_{read,write,total}_avg_kbps` | ops/s values mislabeled as KB/s | true KB/s (from `disk.*_bytes`) |
| `bench_{read,write,}iops_avg`, `client_iops_avg` | divided-by-4 IOPS estimates | real ops/s |

Any query that aggregates, averages, or plots these columns **must** consult
`{bench,client}_has_legacy_disk_iops_estimate` (or branch on the row's
`schema_version` marker) and must not mix values across eras into one
series/axes; the shipped dashboard's era-filtered panels are the reference
pattern.

## Getting data in

`site.yml` uploads automatically when `archive_cfg.yaml` + `PGPASSWORD` are set.
Manual upload:

```bash
export PGPASSWORD='...'
python3 scripts/upload_db_cpt_result.py results/.../YOUR-master.json \
  --host HOST --database DATABASE --user USER --table db_cpt_rhel_data
```

Each upload refreshes `db_cpt_rhel_runs_v`. View only:

```bash
python3 scripts/upload_db_cpt_result.py --apply-grafana-views-only \
  --host HOST --database DATABASE --user USER
```

If pass/fail shows blank in Grafana, the master row’s `"result"` is null — usually
no baseline for that profile yet. See [cpt-developer.md](cpt-developer.md).
