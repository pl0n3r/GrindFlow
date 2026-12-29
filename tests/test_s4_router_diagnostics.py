"""Synthetic read-only tests for the manual Hostinger router inspector."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/s4-router-diagnostics.sh"
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/s4-router-diagnostics.yml"


class S4RouterDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.email", "synthetic@example.test"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.name", "Fixture"], cwd=self.root, check=True)
        route_file = self.root / "symfony/config/routes.yaml"
        route_file.parent.mkdir(parents=True)
        route_file.write_text("controllers: []\n", encoding="utf8")
        controller = self.root / "symfony/src/Http/Controller/LibraryCollectionsController.php"
        controller.parent.mkdir(parents=True)
        controller.write_text("<?php // fixture\n", encoding="utf8")
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-qm", "fixture"], cwd=self.root, check=True)
        self.sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()

    def run_inspection(self, sha: str | None, *args: str, extra_env=None):
        env = os.environ.copy()
        env.pop("EXPECTED_SHA", None)
        if sha is not None:
            env["EXPECTED_SHA"] = sha
        if extra_env:
            env.update(extra_env)
        return subprocess.run(["bash", str(SCRIPT), *args], cwd=self.root, env=env,
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=15, check=False)

    def test_read_only_sanitized_states(self):
        before = subprocess.check_output(["git", "status", "--porcelain"], cwd=self.root, text=True)
        out = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("S4_DIAG_CHECKOUT=MATCH", out.stdout)
        self.assertIn("S4_DIAG_ROUTE_IMPORT=MATCH", out.stdout)
        self.assertIn("S4_DIAG_CONTROLLER_COLLECTIONS=MATCH", out.stdout)
        self.assertIn("S4_DIAG_CONTROLLER_PLANS=MISSING", out.stdout)
        self.assertIn("S4_DIAG_CACHE=MISSING", out.stdout)
        self.assertIn("S4_DIAG_READ_ONLY=MATCH", out.stdout)
        self.assertNotIn(str(self.root), out.stdout + out.stderr)
        self.assertNotIn(self.sha, out.stdout + out.stderr)
        after = subprocess.check_output(["git", "status", "--porcelain"], cwd=self.root, text=True)
        self.assertEqual(before, after)

    def test_rejects_wrong_sha_and_arguments(self):
        self.assertEqual(self.run_inspection("0" * 40, "--read-only").returncode, 1)
        self.assertEqual(self.run_inspection(None, "--read-only").returncode, 2)
        self.assertEqual(self.run_inspection(self.sha, "--change-cache").returncode, 2)

    def test_detects_worktree_drift_without_modifying_it(self):
        file = self.root / "symfony/config/routes.yaml"
        file.write_text("controllers: [missing]\n", encoding="utf8")
        content_before = file.read_bytes()
        result = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(result.returncode, 0)
        self.assertIn("S4_DIAG_ROUTE_IMPORT=DRIFT", result.stdout)
        self.assertEqual(content_before, file.read_bytes())


    def test_each_diagnostic_value_is_in_the_approved_four_categories(self):
        """Every output line is categorical, even on negative paths."""

        for case in (
            (self.sha, ("--read-only",)),
            ("0" * 40, ("--read-only",)),
            (None, ("--read-only",)),
            (self.sha, ("--not-allowed",)),
        ):
            with self.subTest(case=case):
                result = self.run_inspection(case[0], *case[1])
                for line in result.stdout.splitlines():
                    self.assertRegex(
                        line, r"^S4_DIAG_[A-Z_]+=(MATCH|DRIFT|MISSING|UNKNOWN)$"
                    )
                self.assertNotIn(self.sha, result.stdout + result.stderr)
                self.assertNotIn(str(self.root), result.stdout + result.stderr)

    def test_missing_route_literals_are_unknown_not_runtime_failure(self):
        """Compiled Symfony routes may omit literal names after optimization."""
        cache = self.root / "symfony/var/cache/prod"
        cache.mkdir(parents=True)
        (cache / "cached.php").write_text("<?php // optimized routes\n", encoding="utf8")
        out = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(out.returncode, 0)
        self.assertIn("S4_DIAG_CACHE=MATCH", out.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTE_COLLECTIONS=UNKNOWN", out.stdout)


    def test_decimal_ssh_port_boundaries_from_workflow(self):
        """Exercise the literal workflow validation without SSH or secrets."""
        source = WORKFLOW.read_text(encoding="utf8").splitlines()
        start = next((index for index, line in enumerate(source)
                      if '[[ "$SSH_PORT" =~ ^[0-9]{1,5}$ ]]' in line), None)
        self.assertIsNotNone(start, "The workflow must validate port characters")
        end = next((index for index in range(start, len(source))
                    if "(( SSH_PORT >= 1 && SSH_PORT <= 65535 ))" in source[index]), None)
        self.assertIsNotNone(end, "The workflow must enforce port bounds")
        commands = "\n".join(line.removeprefix("          ") for line in source[start:end + 1])
        script = 'set -euo pipefail\n' + commands + '\nprintf "%s\\n" "$SSH_PORT"\n'
        for value, expected in (("1", "1"), ("00001", "1"), ("080", "80"),
                                ("09", "9"), ("65535", "65535"), ("0", None),
                                ("65536", None), ("00000", None), ("09x", None),
                                ("-1", None), ("", None), ("000001", None)):
            with self.subTest(port=value):
                result = subprocess.run(["bash", "-c", script], env={**os.environ, "SSH_PORT": value},
                                        text=True, capture_output=True, timeout=5, check=False)
                self.assertEqual(result.returncode == 0, expected is not None, result.stderr)
                if expected is not None:
                    self.assertEqual(result.stdout.strip(), expected)
                else:
                    self.assertEqual(result.stdout, "")

    def test_compiled_route_cache_match_only_in_router_file(self):
        """A synthetic router literal matches; unrelated files and absent routes do not."""
        cache = self.root / "symfony/var/cache/prod"
        cache.mkdir(parents=True)
        route_literal = "/api/admin/library/collections"
        (cache / "cached.php").write_text(f"<?php // {route_literal}\n", encoding="utf8")
        out = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("S4_DIAG_CACHE_ROUTE_COLLECTIONS=UNKNOWN", out.stdout)

        router_file = cache / "routes.php"
        router_file.write_text(f"<?php return ['{route_literal}' => []];\n", encoding="utf8")
        out = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("S4_DIAG_CACHE_ROUTE_COLLECTIONS=MATCH", out.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTE_PLANS=UNKNOWN", out.stdout)

        router_file.write_text("<?php // other fixture route\n", encoding="utf8")
        out = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("S4_DIAG_CACHE_ROUTE_COLLECTIONS=UNKNOWN", out.stdout)



    def test_cache_scan_failures_are_atomic_and_private(self):
        """Enumeration failures, grep errors and hostile stdout fail closed."""
        cache = self.root / "symfony/var/cache/prod"
        cache.mkdir(parents=True)
        (cache / "routes.php").write_text(
            "<?php // /api/admin/library/collections\n", encoding="utf8"
        )
        bin_dir = self.root / "scan-stubs"
        bin_dir.mkdir()
        fake_find, fake_grep = bin_dir / "find", bin_dir / "grep"
        cases = (
            ("find_fails_after_partial",
             "#!/bin/bash\nprintf '%s\\0' 'symfony/var/cache/prod/routes.php'\n"
             "printf 'UNSAFE_SYNTHETIC_FIND\\n'\nexit 7\n",
             "#!/bin/bash\nexit 0\n"),
            ("grep_fails_after_first_match",
             "#!/bin/bash\nprintf '%s\\0' 'symfony/var/cache/prod/routes.php'\n",
             "#!/bin/bash\nfor arg in \"$@\"; do\n"
             "  if [[ \"$arg\" == '/api/admin/library/collections' ]]; then exit 0; fi\n"
             "done\nprintf 'UNSAFE_SYNTHETIC_GREP\\n'\nexit 2\n"),
            ("grep_injects_stdout",
             "#!/bin/bash\nprintf '%s\\0' 'symfony/var/cache/prod/routes.php'\n",
             "#!/bin/bash\nprintf 'UNSAFE_SYNTHETIC_GREP\\n'\nexit 0\n"),
            ("find_injects_invalid_path",
             "#!/bin/bash\nprintf 'UNSAFE_SYNTHETIC_FIND\\n'\nexit 0\n",
             "#!/bin/bash\nexit 0\n"),
        )
        expected = [
            f"S4_DIAG_CACHE_ROUTE_{label}=UNKNOWN"
            for label in ("COLLECTIONS", "PLANS", "AUTOMATION", "PRIVACY", "DSR", "REPORTS")
        ]
        for case_name, find_code, grep_code in cases:
            with self.subTest(case=case_name):
                fake_find.write_text(find_code, encoding="utf8")
                fake_grep.write_text(grep_code, encoding="utf8")
                fake_find.chmod(0o700)
                fake_grep.chmod(0o700)
                before = subprocess.check_output(
                    ["git", "status", "--porcelain"], cwd=self.root, text=True
                )
                out = self.run_inspection(
                    self.sha, "--read-only",
                    extra_env={"PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")},
                )
                after = subprocess.check_output(
                    ["git", "status", "--porcelain"], cwd=self.root, text=True
                )
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(before, after)
                lines = out.stdout.splitlines()
                self.assertEqual(len(lines), 23, out.stdout)
                self.assertEqual(lines[11], "S4_DIAG_CACHE=MATCH")
                self.assertEqual(lines[12], "S4_DIAG_CACHE_ROUTER_FILES=UNKNOWN")
                self.assertEqual(lines[13:19], expected)
                self.assertEqual(lines[-1], "S4_DIAG_READ_ONLY=MATCH")
                self.assertNotIn("UNSAFE_SYNTHETIC", out.stdout + out.stderr)
                self.assertNotIn(str(self.root), out.stdout + out.stderr)


    def test_ssh_failure_exit_categories_are_sanitized(self):
        """Run the actual workflow's SSH step with a synthetic local ssh stub."""
        source = WORKFLOW.read_text(encoding="utf8").splitlines()
        step = source.index("      - name: Inspect Hostinger without production writes")
        run = next(i for i in range(step + 1, len(source))
                   if source[i] == "        run: |")
        stop = next(i for i in range(run + 1, len(source))
                    if source[i].startswith("      - name: "))
        shell = "\n".join(line[10:] if line.startswith("          ") else line
                          for line in source[run + 1:stop])
        self.assertIn("StrictHostKeyChecking=yes", shell)
        self.assertIn("BatchMode=yes", shell)
        self.assertIn("-- --read-only", shell)

        bindir = self.root / "synthetic-bin"
        bindir.mkdir()
        fake_ssh = bindir / "ssh"
        fake_ssh.write_text(
            "#!/bin/bash\n"
            "printf '%s\\n' \"${MOCK_SSH_STDOUT-UNSAFE_SYNTHETIC_STDOUT}\"\n"
            "printf '%s\\n' 'UNSAFE_SYNTHETIC_STDERR' >&2\n"
            "exit \"${MOCK_SSH_EXIT}\"\n", encoding="utf8"
        )
        fake_ssh.chmod(0o700)
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "s4-router-diagnostics.sh").write_text(
            SCRIPT.read_text(encoding="utf8"), encoding="utf8"
        )
        # A complete remote helper emits precisely these 23 ordered fields.
        valid_lines = tuple(
            f"S4_DIAG_{label}=MATCH" for label in (
                "CHECKOUT", "ROUTE_IMPORT", "CONTROLLER_COLLECTIONS",
                "CONTROLLER_PLANS", "CONTROLLER_AUTOMATION", "CONTROLLER_PRIVACY",
                "CONTROLLER_DSR", "CONTROLLER_REPORTS", "COMPOSER_LOCK",
                "AUTOLOAD", "RELEASE_MARKER", "CACHE",
                "CACHE_ROUTER_FILES", "CACHE_ROUTE_COLLECTIONS", "CACHE_ROUTE_PLANS",
                "CACHE_ROUTE_AUTOMATION", "CACHE_ROUTE_PRIVACY",
                "CACHE_ROUTE_DSR", "CACHE_ROUTE_REPORTS",
                "CACHE_MATCHER_LINKAGE", "CACHE_MATCHER_REPORTS", "CACHE_MATCHER_PLANS", "READ_ONLY",
            )
        )
        self.assertEqual(len(valid_lines), 23)
        for exit_code, expected, output in (
            (255, "TRANSPORT_OR_REMOTE_255", "UNSAFE_SYNTHETIC_STDOUT"),
            (1, "REMOTE_EXIT_1_EMPTY_STDOUT", ""),
            (1, "REMOTE_EXIT_1", "UNSAFE_SYNTHETIC_STDOUT"),
            (1, "CHECKOUT_DRIFT", "S4_DIAG_CHECKOUT=DRIFT"),
            (1, "CHECKOUT_DRIFT_EXTRA_STDOUT",
             "S4_DIAG_CHECKOUT=DRIFT\nUNSAFE_SYNTHETIC_STDOUT"),
            (1, "REMOTE_EXIT_1", "UNSAFE_SYNTHETIC_STDOUT\nS4_DIAG_CHECKOUT=DRIFT"),
            (1, "REMOTE_EXIT_1", "S4_DIAG_CHECKOUT=DRIFT_FAKE"),
            (1, "REMOTE_EXIT_1", "S4_DIAG_CHECKOUT=DRIFT\rUNSAFE_SYNTHETIC_STDOUT"),
            (1, "HELPER_VALID_PREFIX_01_OF_23", valid_lines[0]),
            (1, "HELPER_VALID_PREFIX_03_OF_23", "\n".join(valid_lines[:3])),
            (1, "HELPER_VALID_PREFIX_22_OF_23", "\n".join(valid_lines[:-1])),
            (1, "HELPER_STARTED_EXIT_1",
             "S4_DIAG_CHECKOUT=MATCH\nUNSAFE_SYNTHETIC_STDOUT"),
            (1, "HELPER_STARTED_EXIT_1",
             "\n".join((valid_lines[0], valid_lines[2]))),
            (1, "HELPER_STARTED_EXIT_1", "\n".join(valid_lines) +
             "\nUNSAFE_SYNTHETIC_STDOUT"),
            (1, "REMOTE_EXIT_1", "UNSAFE_SYNTHETIC_STDOUT\nS4_DIAG_CHECKOUT=MATCH"),
            (1, "REMOTE_EXIT_1", "S4_DIAG_CHECKOUT=MATCH_FAKE"),
            (2, "REMOTE_EXIT_2", "UNSAFE_SYNTHETIC_STDOUT"),
            (17, "REMOTE_EXIT_OTHER", "UNSAFE_SYNTHETIC_STDOUT"),
        ):
            with self.subTest(exit_code=exit_code, output=output):
                summary = self.root / "summary"
                summary.unlink(missing_ok=True)
                env = {
                    **os.environ,
                    "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", ""),
                    "MOCK_SSH_EXIT": str(exit_code),
                    "MOCK_SSH_STDOUT": output,
                    "EXPECTED_SHA": self.sha,
                    "SSH_HOST": "synthetic.invalid",
                    "SSH_USER": "synthetic",
                    "SSH_PORT": "22",
                    "GIT_ROOT": "/synthetic/checkout",
                    "DEPLOY_SSH_KEY": "synthetic-private-key",
                    "HOSTINGER_KNOWN_HOSTS": "synthetic-known-hosts",
                    "GITHUB_STEP_SUMMARY": str(summary),
                }
                result = subprocess.run(
                    ["bash", "-c", shell], cwd=self.root, env=env,
                    text=True, capture_output=True, timeout=10, check=False
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"failed ({expected}); details withheld.", result.stdout)
                summary_text = summary.read_text(encoding="utf8") if summary.exists() else ""
                public = result.stdout + result.stderr + summary_text
                self.assertNotIn("UNSAFE_SYNTHETIC", public)
                self.assertNotIn("S4_DIAG_CHECKOUT=DRIFT", public)
                self.assertNotIn("S4_DIAG_CHECKOUT=MATCH", public)
                self.assertNotIn("synthetic-private-key", public)
                self.assertNotIn("synthetic-known-hosts", public)
                self.assertNotIn("synthetic.invalid", public)
                self.assertNotIn("/synthetic/checkout", public)

    def test_cache_router_file_inventory_states(self):
        """Distinguish missing router candidates from inconclusive literal search."""
        missing = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertIn("S4_DIAG_CACHE=MISSING", missing.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTER_FILES=MISSING", missing.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=UNKNOWN", missing.stdout)

        cache = self.root / "symfony/var/cache/prod"
        cache.mkdir(parents=True)
        empty = self.run_inspection(self.sha, "--read-only")
        self.assertIn("S4_DIAG_CACHE=MATCH", empty.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTER_FILES=MISSING", empty.stdout)
        (cache / "optimized.php").write_text("<?php // opaque fixture\n", encoding="utf8")
        opaque = self.run_inspection(self.sha, "--read-only")
        self.assertIn("S4_DIAG_CACHE_ROUTER_FILES=MISSING", opaque.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=UNKNOWN", opaque.stdout)

        router = cache / "matcher_routes.php"
        router.write_text("<?php // optimized router without route literal\n", encoding="utf8")
        no_literal = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(no_literal.returncode, 0, no_literal.stderr)
        self.assertIn("S4_DIAG_CACHE_ROUTER_FILES=MATCH", no_literal.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=UNKNOWN", no_literal.stdout)
        router.write_text("<?php // /api/admin/reports/cross-module\n", encoding="utf8")
        literal = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(literal.returncode, 0, literal.stderr)
        self.assertIn("S4_DIAG_CACHE_ROUTER_FILES=MATCH", literal.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=MATCH", literal.stdout)
        for observed in (missing, empty, opaque, no_literal, literal):
            self.assertEqual(len(observed.stdout.splitlines()), 23, observed.stdout)
            self.assertIn("S4_DIAG_READ_ONLY=MATCH", observed.stdout)
            self.assertNotIn("S4_DIAG_CACHE_ROUTE_REPORTS=MISSING", observed.stdout)
            self.assertNotIn(str(self.root), observed.stdout + observed.stderr)
            self.assertNotIn(self.sha, observed.stdout + observed.stderr)

    def test_reports_route_cache_match_and_unknown(self):
        """The Reports 404 must be diagnosed through compiled router files."""
        cache = self.root / "symfony/var/cache/prod"
        cache.mkdir(parents=True)
        router = cache / "matcher_routes.php"
        route = "/api/admin/reports/cross-module"
        router.write_text(f"<?php return ['{route}' => []];\n", encoding="utf8")
        before = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=self.root, text=True
        )
        present = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(present.returncode, 0, present.stderr)
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=MATCH", present.stdout)
        self.assertIn("S4_DIAG_CONTROLLER_REPORTS=MISSING", present.stdout)
        self.assertEqual(
            subprocess.check_output(["git", "status", "--porcelain"], cwd=self.root, text=True),
            before,
        )
        router.write_text("<?php // unrelated cached route\n", encoding="utf8")
        absent = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(absent.returncode, 0, absent.stderr)
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=UNKNOWN", absent.stdout)
        router.unlink()
        cache.rmdir()
        missing = self.run_inspection(self.sha, "--read-only")
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertIn("S4_DIAG_CACHE=MISSING", missing.stdout)
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=UNKNOWN", missing.stdout)

    def _synthetic_workflow_inspection(self, remote_output, exit_code=0):
        """Run the actual workflow SSH step with a synthetic, untrusted response."""
        source = WORKFLOW.read_text(encoding="utf8").splitlines()
        step = source.index("      - name: Inspect Hostinger without production writes")
        run = next(i for i in range(step + 1, len(source))
                   if source[i] == "        run: |")
        stop = next(i for i in range(run + 1, len(source))
                    if source[i].startswith("      - name: "))
        shell = "\n".join(line[10:] if line.startswith("          ") else line
                          for line in source[run + 1:stop])
        bin_dir = self.root / "synthetic-workflow-bin"
        bin_dir.mkdir(exist_ok=True)
        fake_ssh = bin_dir / "ssh"
        fake_ssh.write_text(
            "#!/bin/bash\n"
            'printf "%s\\n" "$MOCK_SSH_STDOUT"\n'
            'printf "%s\\n" "UNSAFE_SYNTHETIC_STDERR" >&2\n'
            'exit "$MOCK_SSH_EXIT"\n',
            encoding="utf8",
        )
        fake_ssh.chmod(0o700)
        scripts = self.root / "scripts"
        scripts.mkdir(exist_ok=True)
        (scripts / "s4-router-diagnostics.sh").write_text(
            SCRIPT.read_text(encoding="utf8"), encoding="utf8"
        )
        summary = self.root / "diagnostics-summary"
        summary.unlink(missing_ok=True)
        env = {
            **os.environ,
            "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            "MOCK_SSH_EXIT": str(exit_code),
            "MOCK_SSH_STDOUT": remote_output,
            "EXPECTED_SHA": self.sha,
            "SSH_HOST": "synthetic.invalid",
            "SSH_USER": "synthetic",
            "SSH_PORT": "22",
            "GIT_ROOT": "/synthetic/checkout",
            "DEPLOY_SSH_KEY": "synthetic-private-key",
            "HOSTINGER_KNOWN_HOSTS": "synthetic-known-hosts",
            "GITHUB_STEP_SUMMARY": str(summary),
        }
        result = subprocess.run(
            ["bash", "-c", shell], cwd=self.root, env=env, text=True,
            capture_output=True, timeout=10, check=False,
        )
        return result, summary.read_text(encoding="utf8") if summary.exists() else ""

    def test_workflow_logs_only_validated_report_categories(self):
        fields = (
            "CHECKOUT", "ROUTE_IMPORT", "CONTROLLER_COLLECTIONS",
            "CONTROLLER_PLANS", "CONTROLLER_AUTOMATION", "CONTROLLER_PRIVACY",
            "CONTROLLER_DSR", "CONTROLLER_REPORTS", "COMPOSER_LOCK",
            "AUTOLOAD", "RELEASE_MARKER", "CACHE",
            "CACHE_ROUTER_FILES", "CACHE_ROUTE_COLLECTIONS", "CACHE_ROUTE_PLANS",
            "CACHE_ROUTE_AUTOMATION", "CACHE_ROUTE_PRIVACY",
            "CACHE_ROUTE_DSR", "CACHE_ROUTE_REPORTS",
                "CACHE_MATCHER_LINKAGE", "CACHE_MATCHER_REPORTS", "CACHE_MATCHER_PLANS", "READ_ONLY",
        )
        remote = "\n".join(f"S4_DIAG_{field}=MATCH" for field in fields)
        result, summary = self._synthetic_workflow_inspection(remote)
        self.assertEqual(result.returncode, 0, result.stderr)
        exposed = (
            "CHECKOUT", "ROUTE_IMPORT", "CONTROLLER_REPORTS",
            "AUTOLOAD", "RELEASE_MARKER", "CACHE", "CACHE_ROUTER_FILES", "CACHE_ROUTE_REPORTS",
            "CACHE_MATCHER_LINKAGE", "CACHE_MATCHER_REPORTS", "CACHE_MATCHER_PLANS",
        )
        self.assertEqual(
            result.stdout.splitlines(),
            [f"S4_DIAG_{field}=MATCH" for field in exposed],
        )
        self.assertIn("S4_DIAG_CACHE_ROUTE_REPORTS=MATCH", summary)
        public = result.stdout + result.stderr + summary
        for private in ("UNSAFE_SYNTHETIC_STDERR", "synthetic-private-key",
                        "synthetic-known-hosts", "synthetic.invalid", "/synthetic/checkout"):
            self.assertNotIn(private, public)

    def test_failure_never_echoes_untrusted_remote_output(self):
        fields = (
            "CHECKOUT", "ROUTE_IMPORT", "CONTROLLER_COLLECTIONS",
            "CONTROLLER_PLANS", "CONTROLLER_AUTOMATION", "CONTROLLER_PRIVACY",
            "CONTROLLER_DSR", "CONTROLLER_REPORTS", "COMPOSER_LOCK",
            "AUTOLOAD", "RELEASE_MARKER", "CACHE",
            "CACHE_ROUTER_FILES", "CACHE_ROUTE_COLLECTIONS", "CACHE_ROUTE_PLANS",
            "CACHE_ROUTE_AUTOMATION", "CACHE_ROUTE_PRIVACY",
            "CACHE_ROUTE_DSR", "CACHE_ROUTE_REPORTS",
                "CACHE_MATCHER_LINKAGE", "CACHE_MATCHER_REPORTS", "CACHE_MATCHER_PLANS", "READ_ONLY",
        )
        valid = [f"S4_DIAG_{field}=MATCH" for field in fields]
        for case in (
            "\n".join(valid) + "\nUNSAFE_REMOTE_EXTRA",
            "\n".join([valid[0], valid[2], valid[1], *valid[3:]]),
            "\n".join(valid[:-1]) + "\nUNSAFE_REMOTE_FINAL",
            "\n".join(valid).replace("CACHE_MATCHER_LINKAGE=MATCH", "CACHE_MATCHER_LINKAGE=UNKNOWN"),
            "\n".join(valid).replace("CACHE_MATCHER_REPORTS=MATCH", "CACHE_MATCHER_REPORTS=DRIFT"),
        ):
            with self.subTest(case=case[-35:]):
                result, summary = self._synthetic_workflow_inspection(case)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(summary, "")
                public = result.stdout + result.stderr
                self.assertNotIn("S4_DIAG_", public)
                self.assertNotIn("UNSAFE_REMOTE_", public)
                self.assertNotIn("UNSAFE_SYNTHETIC_STDERR", public)
                self.assertNotIn("synthetic-private-key", public)


    def make_matcher_fixture(self):
        cache = self.root / "symfony/var/cache/prod"
        compiled = cache / "ContainerAbc" / "GrindFlow_KernelProdContainer.php"
        compiled.parent.mkdir(parents=True)
        entry = cache / compiled.name
        entry.write_text(r"""<?php
if (!include __DIR__.'/ContainerAbc/GrindFlow_KernelProdContainer.php') { return; }
return new \ContainerAbc\GrindFlow_KernelProdContainer([], __DIR__.\DIRECTORY_SEPARATOR.'ContainerAbc');
""")
        compiled.write_text(r"""<?php
namespace ContainerAbc;
class GrindFlow_KernelProdContainer extends Container {
    public function __construct($a, $containerDir) {
        $this->targetDir = \dirname($containerDir);
    }
    protected static function getRouterService($container) {
        $instance = new \Symfony\Bundle\FrameworkBundle\Routing\Router([], '', [
            'cache_dir' => $container->targetDir.'',
            'debug' => false,
            'matcher_class' => 'Symfony\\Bundle\\FrameworkBundle\\Routing\\RedirectableCompiledUrlMatcher',
        ]);
        return $container->services['router'] = $instance;
    }
}
""")
        framework = self.root / "symfony/vendor/symfony/framework-bundle/Routing/Router.php"
        framework.parent.mkdir(parents=True)
        framework.write_text(r"""<?php
use Symfony\Component\Routing\Router as BaseRouter;
class Router extends BaseRouter {}
""")
        base = self.root / "symfony/vendor/symfony/routing/Router.php"
        base.parent.mkdir(parents=True)
        base.write_text("""<?php
class Router {
    public function getMatcher() {
        $cache = $this->getConfigCacheFactory()->cache($this->options['cache_dir'].'/url_matching_routes.php', function ($cache) {});
        return $this->matcher = new $this->options['matcher_class'](self::getCompiledRoutes($cache->getPath()), $this->context);
    }
}
""")
        matcher = cache / "url_matching_routes.php"
        matcher.write_text("""<?php
return [false, [
    '/api/admin/reports/cross-module' => [[['_route' => 'grindflow_cross_module_report']]],
    '/api/admin/plans' => [[['_route' => 'grindflow_plan_limits_list']]],
]];
""")
        return cache, entry, compiled, matcher

    def assert_matcher_states(self, expected, extra_env=None):
        out = self.run_inspection(self.sha, "--read-only", extra_env=extra_env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual([line for line in out.stdout.splitlines()
                          if line.startswith("S4_DIAG_CACHE_MATCHER_")],
                         [f"S4_DIAG_CACHE_MATCHER_{field}={state}"
                          for field, state in zip(("LINKAGE", "REPORTS", "PLANS"), expected)])
        self.assertNotIn("UNSAFE_SYNTHETIC", out.stdout + out.stderr)
        self.assertNotIn(str(self.root), out.stdout + out.stderr)
        return out

    def test_static_linkage_ignores_decoy_and_does_not_write(self):
        cache, entry, compiled, matcher = self.make_matcher_fixture()
        before = {p: p.read_bytes() for p in self.root.joinpath("symfony").rglob("*") if p.is_file()}
        self.assert_matcher_states(("MATCH", "MATCH", "MATCH"))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.joinpath("symfony").rglob("*") if p.is_file()})
        original = matcher.read_text()
        (cache / "decoy_matcher.php").write_text(original)
        matcher.write_text("\n".join(line for line in original.splitlines() if "cross-module" not in line))
        self.assert_matcher_states(("MATCH", "MISSING", "MATCH"))
        matcher.unlink()
        self.assert_matcher_states(("MISSING", "UNKNOWN", "UNKNOWN"))

    def test_static_linkage_fails_closed_on_ambiguous_unsafe_inputs(self):
        cache, entry, compiled, matcher = self.make_matcher_fixture()
        unknown = ("UNKNOWN",) * 3
        original = compiled.read_text()
        compiled.write_text(original.replace("$container->targetDir.''", "$container->getDynamicDir()"))
        self.assert_matcher_states(unknown)
        compiled.write_text(original)
        other = cache / "ContainerOther"
        other.mkdir()
        self.assert_matcher_states(unknown)
        other.rmdir()
        original = matcher.read_text()
        matcher.unlink()
        outside = self.root / "UNSAFE_SYNTHETIC_OUTSIDE.php"
        outside.write_text(original)
        matcher.symlink_to(outside)
        self.assert_matcher_states(unknown)
        matcher.unlink()
        matcher.write_bytes(b"x" * (1024 * 1024 + 1))
        self.assert_matcher_states(unknown)
        matcher.write_text(original)
        matcher.chmod(0)
        self.addCleanup(lambda: matcher.chmod(0o600))
        self.assert_matcher_states(unknown)
        matcher.chmod(0o600)
        matcher.write_text(original.replace("return [", "file_put_contents('UNSAFE_SYNTHETIC_EXECUTED', 'x');\nreturn [", 1))
        self.assert_matcher_states(unknown)
        self.assertFalse((self.root / "UNSAFE_SYNTHETIC_EXECUTED").exists())
        matcher.write_text(original)
        # A path embedded in a comment or string is not a PHP route entry.
        matcher.write_text(original.replace("    '/api/admin/reports/cross-module'", "    // '/api/admin/reports/cross-module'"))
        self.assert_matcher_states(("MATCH", "MISSING", "MATCH"))
        matcher.write_text(original)
        entry.write_text(entry.read_text().replace("include __DIR__.", "include $dynamic."))
        self.assert_matcher_states(unknown)

    def test_static_parser_hostile_stdout_is_rejected(self):
        self.make_matcher_fixture()
        bin_dir = self.root / "parser-stubs"
        bin_dir.mkdir()
        stub = bin_dir / "python3"
        stub.write_text("#!/bin/bash\nprintf '%s\\n' 'UNSAFE_SYNTHETIC_PARSER'\n")
        stub.chmod(0o700)
        self.assert_matcher_states(("UNKNOWN",) * 3,
                                   {"PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")})


if __name__ == "__main__":
    unittest.main()
