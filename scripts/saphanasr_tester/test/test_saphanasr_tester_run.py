"""Unit tests of saphanasr_tester_run.py.

Each test runs the script as a program, with fake_tester.py in the PATH in
place of SAPHanaSR-testCluster. The case files say what the stand-in does.
"""

import ast
import json
import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "saphanasr_tester_run.py"
FAKE_TESTER = Path(__file__).resolve().parent / "fake_tester.py"
NODES = ["--nodes", "node1", "node2"]
SKIPPED = "Not run because a case before it failed"
# The report that the run playbook wrote for the same results, before the
# script replaced the playbook.
PLAYBOOK_REPORT = """\
<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="saphanasr_tester" tests="3" failures="1" errors="0" skipped="1">
  <testcase classname="angi-ScaleUp" name="one" time="12">
  </testcase>
  <testcase classname="angi-ScaleUp" name="two" time="34">
    <failure message="Return code: 1. Failed steps: step30, final40. See two.log"/>
  </testcase>
  <testcase classname="angi-ScaleUp" name="three">
    <skipped message="Not run because a case before it failed"/>
  </testcase>
</testsuite>
"""


class Sandbox:
    """The directories and the stand-in tester for one run of the script."""

    def __init__(self, path):
        self.path = path
        self.results = path / "results"
        self.suite = path / "json" / "angi-ScaleUp"
        self.suite.mkdir(parents=True)
        (self.suite / "defaults.json").write_text("{}")
        self.results.mkdir()
        (self.results / "properties.json").write_text("{}")
        bin_dir = path / "bin"
        bin_dir.mkdir()
        tester = bin_dir / "SAPHanaSR-testCluster"
        tester.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_TESTER}" "$@"\n')
        tester.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def add_cases(self, **cases):
        """Write one case file for each name, with the behaviour of the stand-in."""
        for name, behaviour in cases.items():
            (self.suite / f"{name}.json").write_text(json.dumps(behaviour))

    def command(self, *options):
        """Return the command line of the script with the sandbox directories."""
        command = [sys.executable, str(SCRIPT), "--pause", "0"]
        command += ["--results-dir", str(self.results)]
        command += ["--tests-dir", str(self.path / "json")]
        return command + list(options)

    def run(self, *options, **kwargs):
        """Run the script to its end."""
        kwargs.setdefault("env", self.env)
        return subprocess.run(
            self.command(*options),
            input="Input of the terminal\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=60,
            check=False,
            **kwargs,
        )

    def calls(self):
        """Return the arguments and the directory of each call of the stand-in."""
        calls_file = self.results / "calls.jsonl"
        if not calls_file.exists():
            return []
        return [json.loads(line) for line in calls_file.read_text().splitlines()]

    def report(self):
        """Return the test suite element of the JUnit report."""
        return ET.parse(str(self.results / "junit-saphanasr-tester.xml")).getroot()

    def failure(self, case):
        """Return the failure message of a case in the JUnit report."""
        return self.report().find(f"testcase[@name='{case}']/failure").get("message")


@pytest.fixture(name="sandbox")
def fixture_sandbox(tmp_path):
    """A sandbox with the cases one and three (pass) and two (fails)."""
    sandbox = Sandbox(tmp_path)
    failed_steps = {"step20": "passed", "step30": "failed", "final40": "failed"}
    sandbox.add_cases(
        one={"runtime": 12},
        two={"rc": 1, "runtime": 34, "steps": failed_steps},
        three={},
    )
    return sandbox


def is_running(pid):
    """Return False when the process ended. A zombie process ended."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def wait_for(condition):
    """Wait until the condition is true, for a maximum of 10 seconds."""
    end = time.monotonic() + 10
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return condition()


def test_all_cases_pass(sandbox):
    """All the cases pass: exit code 0 and a report without failures."""
    run = sandbox.run(*NODES, "--cases", "one,three")

    assert run.returncode == 0, run.stderr
    assert "one: passed" in run.stdout
    assert "2 of 2 cases passed" in run.stdout
    report = sandbox.report()
    assert report.attrib == {
        "name": "saphanasr_tester",
        "tests": "2",
        "failures": "0",
        "errors": "0",
        "skipped": "0",
    }
    assert [case.attrib for case in report] == [
        {"classname": "angi-ScaleUp", "name": "one", "time": "12"},
        {"classname": "angi-ScaleUp", "name": "three", "time": "1"},
    ]
    assert not report.findall("testcase/*")
    # The output of the tester is in a file, not on the terminal.
    output = (sandbox.results / "one.out").read_text()
    assert "Output of the case one.json" in output
    assert "Output of the case" not in run.stdout
    # The tester cannot read the input of the terminal.
    assert "Input: ''" in output


def test_failed_case_stops_the_run(sandbox):
    """A case fails: the remaining cases do not run, exit code 1."""
    run = sandbox.run(*NODES, "--cases", "one,two,three", "--pause", "1")

    assert run.returncode == 1
    assert "two: failed (return code: 1)" in run.stdout
    assert "1 of 3 cases passed" in run.stdout
    assert len(sandbox.calls()) == 2
    # One pause, between the cases one and two. No pause after the failed case.
    assert run.stdout.count("Wait 1 seconds") == 1
    report = sandbox.results / "junit-saphanasr-tester.xml"
    assert report.read_text() == PLAYBOOK_REPORT


def test_continue_on_fail(sandbox):
    """With --continue-on-fail the remaining cases run after a failed case."""
    run = sandbox.run(*NODES, "--cases", "one, two, three", "--continue-on-fail")

    assert run.returncode == 1
    assert len(sandbox.calls()) == 3
    report = sandbox.report()
    assert (report.get("failures"), report.get("skipped")) == ("1", "0")
    assert "2 of 3 cases passed" in run.stdout


def test_timeout(sandbox):
    """A case that does not end is stopped, with its child processes."""
    sandbox.add_cases(hang={"hang": True})
    # The result file of an earlier run must not be used for the report.
    (sandbox.results / "hang.json").write_text('{"runtime": 99}')

    run = sandbox.run(*NODES, "--cases", "hang,one", "--case-timeout", "1")

    assert run.returncode == 1
    assert "hang: failed (return code: timeout)" in run.stdout
    expected = "Return code: timeout. Failed steps: . See hang.log"
    assert sandbox.failure("hang") == expected
    assert sandbox.report().find("testcase[@name='hang']").get("time") == "0"
    assert sandbox.report().find("testcase[@name='one']/skipped") is not None
    assert not (sandbox.results / "hang.json").exists()
    child = int((sandbox.results / "hang.pid").read_text())
    assert wait_for(lambda: not is_running(child))


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_interrupt(sandbox, signum):
    """Ctrl-C or SIGTERM stops the tester. The script writes the report."""
    sandbox.add_cases(hang={"hang": True})
    pid_file = sandbox.results / "hang.pid"
    command = sandbox.command(*NODES, "--cases", "one,hang,three")
    with subprocess.Popen(
        command, env=sandbox.env, stdout=subprocess.PIPE, universal_newlines=True
    ) as script:
        try:
            started = wait_for(lambda: pid_file.exists() and pid_file.read_text())
            script.send_signal(signum)
            stdout = script.communicate(timeout=30)[0]
        finally:
            # A script that did not stop must not block the test.
            script.kill()

    assert started
    assert script.returncode == 1
    assert "Interrupted" in stdout
    report = sandbox.report()
    assert (report.get("failures"), report.get("skipped")) == ("1", "1")
    expected = "Return code: interrupted. Failed steps: . See hang.log"
    assert sandbox.failure("hang") == expected
    assert report.find("testcase[@name='three']/skipped").get("message") == SKIPPED
    assert wait_for(lambda: not is_running(int(pid_file.read_text())))


def test_tester_ignores_sigterm(sandbox):
    """A tester that ignores SIGTERM is killed after a delay.

    A second signal in this delay does not stop the script before the kill.
    The command 'timeout' sends SIGTERM two times.
    """
    sandbox.add_cases(hang={"hang": True, "ignore_sigterm": True})
    pid_file = sandbox.results / "hang.pid"
    command = sandbox.command(*NODES, "--cases", "hang")
    with subprocess.Popen(command, env=sandbox.env) as script:
        try:
            started = wait_for(lambda: pid_file.exists() and pid_file.read_text())
            script.send_signal(signal.SIGTERM)
            time.sleep(1)
            script.send_signal(signal.SIGTERM)
            script.wait(timeout=30)
        finally:
            # A script that did not stop must not block the test.
            script.kill()

    assert started
    assert script.returncode == 1
    expected = "Return code: interrupted. Failed steps: . See hang.log"
    assert sandbox.failure("hang") == expected
    assert wait_for(lambda: not is_running(int(pid_file.read_text())))


def test_tester_command(sandbox):
    """The tester gets the options of the script and runs in the results directory."""
    sandbox.run(*NODES, "--cases", "one", "--user", "cloudadmin", "--sudo")

    assert sandbox.calls() == [
        {
            "cwd": str(sandbox.results),
            "argv": [
                "--testFile",
                str(sandbox.suite / "one.json"),
                "--defaultsFile",
                str(sandbox.suite / "defaults.json"),
                "--properties",
                str(sandbox.results / "properties.json"),
                "--remoteNodes",
                "node1",
                "node2",
                "--user",
                "cloudadmin",
                "--sudo",
                "--logFile",
                "one.log",
                "--jsonOut",
                "one.json",
                "--dumpFailures",
            ],
        }
    ]


def test_tester_defaults(sandbox):
    """Without --user and --sudo the tester uses its defaults."""
    sandbox.run(*NODES, "--cases", "one")

    argv = sandbox.calls()[0]["argv"]
    assert "--user" not in argv and "--sudo" not in argv


def test_relative_paths(sandbox):
    """Relative paths are relative to the directory where the script starts."""
    properties = sandbox.path / "my.json"
    properties.write_text("{}")
    command = [sys.executable, str(SCRIPT), *NODES, "--cases", "one"]
    command += ["--results-dir", "new/results", "--tests-dir", "json"]
    command += ["--properties", "my.json"]

    run = subprocess.run(
        command,
        env=sandbox.env,
        cwd=str(sandbox.path),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        universal_newlines=True,
        timeout=60,
        check=False,
    )

    assert run.returncode == 0
    # The script creates the results directory.
    results = sandbox.path / "new" / "results"
    assert f"Results: {results}" in run.stdout
    call = json.loads((results / "calls.jsonl").read_text())
    assert call["cwd"] == str(results)
    assert call["argv"][1] == str(sandbox.suite / "one.json")
    assert call["argv"][5] == str(properties)
    assert (results / "junit-saphanasr-tester.xml").exists()


def test_config_file(sandbox):
    """The config file gives the options. The command line has priority."""
    config = sandbox.path / "runner.json"
    config.write_text('{"nodes": ["vmhana01", "vmhana02"], "user": "a", "sudo": true}')

    run = sandbox.run("--config", str(config), "--cases", "one", "--user", "b")

    assert run.returncode == 0, run.stderr
    argv = sandbox.calls()[0]["argv"]
    assert " ".join(argv[6:12]) == "--remoteNodes vmhana01 vmhana02 --user b --sudo"


@pytest.mark.parametrize(
    "content, message",
    [
        ('{"node": ["a"]}', "unknown key 'node'"),
        ('{"config": "other.json"}', "unknown key 'config'"),
        ('{"nodes": "a"}', "'nodes' must have the type list"),
        ('{"sudo": "false"}', "'sudo' must have the type bool"),
        ('{"pause": true}', "'pause' must have the type int"),
        ('["nodes"]', "not a JSON object"),
        ("{", "runner.json: "),
        (None, "No such file"),
    ],
)
def test_config_file_errors(sandbox, content, message):
    """A config file that is not correct stops the run before the first case."""
    config = sandbox.path / "runner.json"
    if content is not None:
        config.write_text(content)

    run = sandbox.run(*NODES, "--config", str(config), "--cases", "one")

    assert run.returncode == 2
    assert message in run.stderr
    assert not sandbox.calls()


@pytest.mark.parametrize(
    "options",
    [
        ["--cases", "one"],
        [*NODES],
        [*NODES, "--cases", "one,,three"],
        [*NODES, "--cases", "one,one"],
        [*NODES, "--cases", "one", "--case-timeout", "0"],
        [*NODES, "--cases", "one", "--pause", "-1"],
    ],
)
def test_wrong_options(sandbox, options):
    """Missing or wrong options stop the run before the first case."""
    run = sandbox.run(*options)

    assert run.returncode == 2
    assert "error:" in run.stderr
    assert not sandbox.calls()


def test_missing_files(sandbox):
    """A missing case file or properties file stops the run before the first case."""
    (sandbox.results / "properties.json").unlink()

    run = sandbox.run(*NODES, "--cases", "one,nope")

    assert run.returncode == 2
    assert f"Missing file: {sandbox.suite / 'nope.json'}" in run.stderr
    assert f"Missing file: {sandbox.results / 'properties.json'}" in run.stderr
    assert not sandbox.calls()


def test_missing_tester(sandbox):
    """The run does not start if the tester is not installed."""
    run = sandbox.run(*NODES, "--cases", "one", env={"PATH": str(sandbox.path)})

    assert run.returncode == 2
    assert "SAPHanaSR-testCluster is not in the PATH" in run.stderr


def test_results_dir_not_writable(sandbox):
    """The run does not start if the results directory cannot be created."""
    blocker = sandbox.path / "file"
    blocker.write_text("")
    options = ["--properties", str(sandbox.results / "properties.json")]
    options += ["--results-dir", str(blocker / "results")]

    run = sandbox.run(*NODES, "--cases", "one", *options)

    assert run.returncode == 2
    assert "Cannot write to the results directory" in run.stderr


def test_python36_syntax():
    """The script has no syntax that is newer than Python 3.6.

    This finds the most frequent cases (for example ':=' and 'match'), not
    all of them, and it does not find newer functions of the library.
    """
    ast.parse(SCRIPT.read_text(), feature_version=(3, 6))
