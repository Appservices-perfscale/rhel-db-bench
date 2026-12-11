"""Pins the pmdumptext capture-list validation logic in the sampler task.

The bash validation inside playbooks/tasks/pcp-benchmark-sampler.yaml has no
live PCP host to run against in this test suite, so these tests extract the
exact script text from the YAML and execute it under bash with a stub pminfo:
well-formed resolvable names are kept in order (the converter maps log columns
positionally, so order and one-name-per-line matter), malformed /
unavailable / instance-unresolvable names are dropped with a machine-readable
stderr record, and the nothing-resolves path fails loudly instead of starting
an empty capture. The non-executable parts of the task (dropped-name
reporting, the liveness poll, the pminfo discovery chain) are pinned
structurally, mirroring tests/test_db_cpt_rhel_grafana_views.py.
"""

import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

SAMPLER_YAML = (
    Path(__file__).parent.parent / "playbooks" / "tasks" / "pcp-benchmark-sampler.yaml"
)
TEST_YAML = Path(__file__).parent.parent / "playbooks" / "test.yaml"

VALIDATION_TASK = "Keep only PCP-resolvable metrics in the capture list"
START_TASK = "Start PCP pmdumptext during benchmark window"

NAMES_EXPR = "{{ _metrics_pmdumptext_names | map('quote') | join(' ') }}"
PMINFO_OVERRIDE_EXPR = "{{ pcp_pminfo_bin | default('') | trim | quote }}"

# A stub pminfo: it "knows" a few base metrics; only disk.dev.read is
# instance-capable and it reports exactly one instance, nvme0n1.
STUB_PMINFO = """\
#!/bin/bash
if [ "$1" = "-f" ]; then
  case "$2" in
    disk.dev.read) printf 'disk.dev.read\\ninst [0 or "nvme0n1"]\\n'; exit 0 ;;
    kernel.all.cpu.user|mem.util.used|disk.all.read) printf '%s\\nvalue 1\\n' "$2"; exit 0 ;;
    *) exit 1 ;;
  esac
fi
case "$1" in
  kernel.all.cpu.user|mem.util.used|disk.all.read|disk.dev.read) exit 0 ;;
  *) exit 1 ;;
esac
"""

# Well-formed resolvable names are kept; each of the others exercises one
# drop rule: embedded whitespace, unbalanced bracket, empty instance
# qualifier, doubled bracket, unavailable base metric, unknown instance.
MIXED_NAMES = [
    "kernel.all.cpu.user",
    "disk all.read",
    "disk.all.read]",
    "disk.dev.read[]",
    "disk.dev.read[[nvme0n1]",
    "disk.all.read_bytes",
    "disk.dev.read[nvme0n1]",
    "disk.dev.read[sdb]",
    "mem.util.used",
]
EXPECTED_KEPT = [
    "kernel.all.cpu.user",
    "disk.dev.read[nvme0n1]",
    "mem.util.used",
]
EXPECTED_DROPPED = [
    "disk all.read",
    "disk.all.read]",
    "disk.dev.read[]",
    "disk.dev.read[[nvme0n1]",
    "disk.all.read_bytes",
    "disk.dev.read[sdb]",
]


def _extract_shell_block(yaml_text: str, task_name: str) -> str:
    """Extract the 4-space-indented ansible.builtin.shell block of a task."""
    start = yaml_text.index("- name: " + task_name)
    marker = "ansible.builtin.shell: |\n"
    body = yaml_text[yaml_text.index(marker, start) + len(marker):]
    lines = []
    for line in body.splitlines():
        # The shell block ends at the next non-blank line indented less than
        # the block content itself (args:, register:, or the next task).
        if line.strip() and not line.startswith("    "):
            break
        lines.append(line[4:] if line.startswith("    ") else line)
    return "\n".join(lines)


def _write_stub_pminfo(directory: Path) -> Path:
    stub = directory / "pminfo"
    stub.write_text(STUB_PMINFO)
    stub.chmod(0o755)
    return stub


def _run_validation(names: list[str]) -> subprocess.CompletedProcess:
    yaml_text = SAMPLER_YAML.read_text()
    script = _extract_shell_block(yaml_text, VALIDATION_TASK)
    assert NAMES_EXPR in script, "names template expression missing from script"
    assert PMINFO_OVERRIDE_EXPR in script, "pminfo override expression missing"
    with tempfile.TemporaryDirectory() as tmp:
        stub = _write_stub_pminfo(Path(tmp))
        script = script.replace(PMINFO_OVERRIDE_EXPR, shlex.quote(str(stub)))
        script = script.replace(
            NAMES_EXPR, " ".join(shlex.quote(n) for n in names)
        )
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
        )


class PcpSamplerValidationTest(unittest.TestCase):
    def test_mixed_names_kept_in_order_and_dropped_recorded(self) -> None:
        proc = _run_validation(MIXED_NAMES)

        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        # The kept list reaches stdout one validated name per line, in the
        # configured order (stdout_lines contract: the converter maps log
        # columns positionally, so a reordered or re-split list corrupts
        # every sample).
        self.assertEqual(proc.stdout.splitlines(), EXPECTED_KEPT)
        # Every dropped name is recorded on its own stderr line, so the
        # run report and the summary warning can name what is missing.
        dropped_lines = [
            line[len("PCP_METRIC_DROPPED: "):]
            for line in proc.stderr.splitlines()
            if line.startswith("PCP_METRIC_DROPPED: ")
        ]
        self.assertEqual(sorted(dropped_lines), sorted(EXPECTED_DROPPED))
        self.assertIn("dropped from capture", proc.stderr)

    def test_nothing_resolves_fails_loudly(self) -> None:
        proc = _run_validation(["disk.all.read_bytes"])

        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")
        self.assertIn("refusing to start an empty sampler", proc.stderr)

    def test_instance_names_require_pminfo_instance_listing(self) -> None:
        # A resolvable base is not enough: the configured instance must be
        # reported by pminfo -f, or pmdumptext would abort on the name.
        proc = _run_validation(["disk.dev.read[sdb]", "disk.all.read"])

        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["disk.all.read"])
        self.assertIn("PCP_METRIC_DROPPED: disk.dev.read[sdb]", proc.stderr)

    def test_numeric_instance_ids_are_accepted(self) -> None:
        # A numeric instance qualifier (e.g. disk.dev.read[0] selected via the
        # pcp_pmdumptext_metrics override) is a valid pmdumptext metric-spec
        # form: pminfo -f lists each instance as 'inst [N or "name"]', so the
        # check must accept the numeric-id form too, not only the quoted-name
        # form — otherwise numeric qualifiers would always be dropped and the
        # capture would be silently incomplete.
        proc = _run_validation(["disk.dev.read[0]", "disk.dev.read[7]", "mem.util.used"])

        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(
            proc.stdout.splitlines(), ["disk.dev.read[0]", "mem.util.used"]
        )
        self.assertIn("PCP_METRIC_DROPPED: disk.dev.read[7]", proc.stderr)


class PcpSamplerTaskShapeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.yaml_text = SAMPLER_YAML.read_text()

    def test_pminfo_discovery_mirrors_pmdumptext_chain(self) -> None:
        # The preflight must locate pminfo with the same discovery chain the
        # sibling pmdumptext task uses: an override variable, fixed candidate
        # paths, the rpm package-file fallback, then a PATH lookup.
        self.assertIn("PMDUMP={{ pcp_pmdumptext_bin", self.yaml_text)
        self.assertIn("PMINFO={{ pcp_pminfo_bin", self.yaml_text)
        self.assertRegex(
            self.yaml_text,
            r"rpm -ql pcp 2>/dev/null \| grep -E '/pminfo\$'",
            "pminfo lookup must keep the rpm package-file fallback",
        )

    def test_dropped_metrics_are_recorded_and_warned(self) -> None:
        # Drop-and-continue is intentional, but an incomplete capture must be
        # detectable: the dropped names are lifted from the stderr records
        # into a fact and surfaced as a run-summary warning, then carried
        # into the run report by playbooks/test.yaml.
        self.assertIn(
            "- name: Record PCP metrics dropped by the capture preflight",
            self.yaml_text,
        )
        self.assertIn("PCP_METRIC_DROPPED", self.yaml_text)
        self.assertIn(
            "- name: Warn when configured PCP metrics were dropped from the capture",
            self.yaml_text,
        )
        test_yaml = TEST_YAML.read_text()
        self.assertGreaterEqual(
            test_yaml.count("pmdumptext_dropped_metric_names"),
            4,
            "test.yaml must persist, record, and report the dropped names "
            "for both the bench and client captures",
        )

    def test_start_block_polls_liveness_until_output_exists(self) -> None:
        block = _extract_shell_block(self.yaml_text, START_TASK)
        # The startup guard must poll the pid for liveness across a window
        # (a fixed single sleep lets a later abort slip past uncaught) and
        # must require the sampler to have written its header/first line.
        self.assertIn("kill -0", block)
        self.assertIn('deadline=$((SECONDS + 10))', block)
        self.assertIn('[ -s "{{ _metrics_samples_remote_path }}" ]', block)


if __name__ == "__main__":
    unittest.main()
