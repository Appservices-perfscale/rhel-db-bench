"""Pins the two-era disk-unit bridging introduced for issue #10.

Era detection, coalesce fallback precedence, and the null-throughput path of
scripts/db_cpt_rhel_grafana_views.sql, plus the dashboard's era-flag filters,
have no live PostgreSQL to run against in this repo's test suite, so these
tests pin the exact SQL shape structurally: if a regression drops an era
flag, reorders a coalesce, adds a zero fallback that hides missing
throughput, or removes a dashboard era filter, the suite fails.
"""

import json
import re
import unittest
from pathlib import Path

VIEWS_SQL = Path(__file__).parent.parent / "scripts" / "db_cpt_rhel_grafana_views.sql"
DASHBOARD = (
    Path(__file__).parent.parent / "grafana" / "dashboards" / "db-cpt-rhel-overview.json"
)

# Columns carrying pre-#10 divided-by-4 IOPS estimates or ops/s values
# mislabeled as KB/s: any query selecting them must filter pre-cutover rows.
DISK_ERA_COLUMN_RE = re.compile(
    r"\b(bench|client)_(?:disk_(?:read|write|total)_avg_kbps|(?:read_|write_)?iops_avg)\b"
)

# Every baseline_rhel / compare_rhel occurrence in rawSql, with its optional
# format suffix ("sqlstring" is the SQL-safe one).
RELEASE_VARIABLE_RE = re.compile(
    r"\$\{(?:baseline_rhel|compare_rhel)(?::([a-zA-Z]+))?\}"
)

# Every DB-populated filter variable in rawSql: hardware, rhel_family, and
# virtual_users are query variables whose options come from the results
# database — the same attacker-influenced trust class as the release
# variables — so their occurrences must carry the SQL-safe sqlstring format
# too ("regex" escapes regex metacharacters but NOT single quotes, so a
# crafted value could otherwise break out of a single-quoted SQL literal).
FILTER_VARIABLE_RE = re.compile(
    r"\$\{(?:hardware|rhel_family|virtual_users)(?::([a-zA-Z]+))?\}"
)


class GrafanaViewsEraBridgingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.view_sql = VIEWS_SQL.read_text()

    def _assert_sql_shape(self, pattern: str, message: str) -> None:
        self.assertRegex(self.view_sql, re.compile(pattern, re.M), msg=message)

    def _iter_dashboard_raw_sql(self) -> list[str]:
        """Load the dashboard once and walk it, collecting every rawSql string."""
        dash = json.loads(DASHBOARD.read_text())
        sqls: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                if "rawSql" in node:
                    sqls.append(str(node["rawSql"]))
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(dash)
        return sqls

    def test_era_flags_derive_from_schema_version_absence(self) -> None:
        # Era detection must key on the schema_version marker (present in every
        # summary the #10-era converter emits, absent only in pre-#10 rows),
        # not survival of the legacy 'avg_iops_estimated' key: re-processing an
        # old report with --base-json deep-merges the new summary over the old
        # block and keeps stale legacy keys, so key presence would mis-flag a
        # genuinely post-cutover hybrid row as legacy and hide its real IOPS
        # from the era-filtered panels.
        for scope in ("bench", "client"):
            self._assert_sql_shape(
                r"coalesce\(\s*NOT\s*\(d\.data->'monitoring'->'%s'\s*\?\s*'schema_version'\)"
                r"\s*,\s*false\s*\)\s*AS\s*%s_has_legacy_disk_iops_estimate\b"
                % (scope, scope),
                "%s era flag must derive from the absence of schema_version" % scope,
            )

    def test_iops_columns_prefer_real_iops_with_era_gated_legacy_fallback(self) -> None:
        # Fallback precedence: real post-cutover IOPS keys must come first, and
        # the legacy *_iops_estimated keys must serve only as a fallback gated
        # on the schema_version marker. An ungated fallback leaks the
        # divided-by-4 estimate into a schema-2 hybrid row (an old report
        # re-processed with --base-json where the new capture produced no disk
        # data: real keys are JSON null, era flag says post-cutover, coalesce
        # falls through to the stale legacy estimate) — the "real IOPS" panels
        # would then show the estimate as ops/s instead of no data.
        for scope, alias, real_key, legacy_key in (
            ("bench", "bench_iops_avg", "avg_total_iops", "avg_iops_estimated"),
            ("bench", "bench_read_iops_avg", "avg_read_iops", "avg_read_iops_estimated"),
            ("bench", "bench_write_iops_avg", "avg_write_iops", "avg_write_iops_estimated"),
            ("client", "client_iops_avg", "avg_total_iops", "avg_iops_estimated"),
        ):
            self._assert_sql_shape(
                r"coalesce\(\s*"
                r"d\.data->'monitoring'->'%s'->>'%s'\s*,\s*"
                r"CASE WHEN NOT \(d\.data->'monitoring'->'%s' \? 'schema_version'\)\s*"
                r"THEN d\.data->'monitoring'->'%s'->>'%s' END\s*"
                r"\)::numeric\s+AS\s*%s\b"
                % (scope, real_key, scope, scope, legacy_key, alias),
                "%s must coalesce the real %s key before an era-gated legacy "
                "%s fallback" % (alias, real_key, legacy_key),
            )

    def test_disk_kbps_columns_have_no_zero_fallback(self) -> None:
        # Null-throughput rendering path: a count-only capture emits JSON
        # nulls for the disk kbps summary keys; the view must cast them
        # straight through (SQL NULL) so Grafana shows no data, never a
        # coalesce-zero fallback plotting fake zero traffic.
        for scope in ("bench", "client"):
            for direction in ("read", "write", "total"):
                self._assert_sql_shape(
                    r"^\s*\(d\.data->'monitoring'->'%s'->>'avg_disk_%s_kbps'\)"
                    r"::numeric\s+AS\s+%s_disk_%s_avg_kbps\s*,\s*$"
                    % (scope, direction, scope, direction),
                    "%s_disk_%s_avg_kbps must be a plain cast with no "
                    "coalesce-zero fallback" % (scope, direction),
                )

    def test_dashboard_disk_panels_filter_legacy_era_rows(self) -> None:
        panels = self._iter_dashboard_raw_sql()
        checked = 0
        for sql in panels:
            scopes = sorted({m.group(1) for m in DISK_ERA_COLUMN_RE.finditer(sql)})
            for scope in scopes:
                self.assertIn(
                    f"NOT {scope}_has_legacy_disk_iops_estimate",
                    sql,
                    msg="panel selecting %s disk-era columns must filter "
                    "pre-cutover rows via the %s_has_legacy_disk_iops_estimate "
                    "flag" % (scope, scope),
                )
                checked += 1
        self.assertGreater(
            checked,
            0,
            msg="expected the dashboard to have panels selecting disk-era columns",
        )

    def test_dashboard_escapes_release_variables_in_raw_sql(self) -> None:
        # baseline_rhel / compare_rhel are query variables populated from the
        # results database; interpolating them raw into SQL — inside
        # single-quoted literals or double-quoted identifiers (column aliases)
        # — lets a crafted value break out and inject SQL tokens. Every rawSql
        # occurrence must carry Grafana's SQL-safe sqlstring variable format.
        # Release labels belong in panel titles, which are inert presentation
        # text rendered client-side, never in rawSql.
        offenders = []
        for sql in self._iter_dashboard_raw_sql():
            for m in RELEASE_VARIABLE_RE.finditer(sql):
                if m.group(1) != "sqlstring":
                    offenders.append(m.group(0))
        self.assertEqual(
            offenders,
            [],
            msg="rawSql must use ${var:sqlstring} for release variables, "
            "found raw occurrences: %s" % sorted(set(offenders)),
        )

    def test_dashboard_escapes_db_populated_filter_variables_in_raw_sql(self) -> None:
        # hardware / rhel_family / virtual_users are query variables populated
        # from the results database (the same crafted-run-row trust class as
        # the release variables), so they must use the SQL-safe sqlstring
        # format too, never the raw or regex formats: :regex escapes regex
        # metacharacters but not single quotes, so a value with a quote breaks
        # out of a single-quoted SQL literal. The ANY (ARRAY[...]) predicates
        # render the quoted values without literal interpolation.
        offenders = []
        for sql in self._iter_dashboard_raw_sql():
            for m in FILTER_VARIABLE_RE.finditer(sql):
                if m.group(1) != "sqlstring":
                    offenders.append(m.group(0))
        self.assertEqual(
            offenders,
            [],
            msg="rawSql must use ${var:sqlstring} for hardware / "
            "rhel_family / virtual_users, found non-sqlstring "
            "occurrences: %s" % sorted(set(offenders)),
        )


if __name__ == "__main__":
    unittest.main()
