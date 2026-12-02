"""Stand-in for SAPHanaSR-testCluster in the unit tests.

The case file (--testFile) is a JSON object that controls the stand-in:

  rc       return code (default 0)
  runtime  value of 'runtime' in the result file (default 1)
  steps    status of each step in the result file, for example
           {"step20": "passed", "step30": "failed"}
  hang     true: start a child process, write its PID to the file hang.pid
           and do not end
  ignore_sigterm  true: with 'hang', the stand-in and its child process
           ignore SIGTERM

The stand-in adds one line to the file calls.jsonl in its current directory:
its arguments and its current directory. It prints the input that it can read.
"""

import argparse
import json
import os
import signal
import subprocess
import sys
import time


def main():
    """Do what the case file says. Return the return code of the case file."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--testFile")
    parser.add_argument("--logFile")
    parser.add_argument("--jsonOut")
    args = parser.parse_known_args()[0]
    with open("calls.jsonl", "a", encoding="utf-8") as calls:
        calls.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
    with open(args.testFile, encoding="utf-8") as case_file:
        case = json.load(case_file)
    print("Output of the case", os.path.basename(args.testFile), flush=True)
    print("Input:", repr(sys.stdin.read()), flush=True)

    if case.get("hang"):
        if case.get("ignore_sigterm"):
            # The child process inherits this.
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with subprocess.Popen(["sleep", "300"]) as child:
            with open("hang.pid", "w", encoding="utf-8") as pid_file:
                pid_file.write(str(child.pid))
            time.sleep(300)

    steps = {name: {"status": status} for name, status in case.get("steps", {}).items()}
    result = {"steps": steps, "runtime": case.get("runtime", 1)}
    with open(args.jsonOut, "w", encoding="utf-8") as result_file:
        json.dump(result, result_file)
    return case.get("rc", 0)


if __name__ == "__main__":
    sys.exit(main())
