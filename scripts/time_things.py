"""Time the four shared-things model jobs and project them onto a day for 1,000 papers.

Runs every case in backend/tests/fixtures/clerk_eval.json for pick_mentions, describe_mention,
same_thing and kind_of --repeat times, each repeat with a fresh clerk so its answer cache
does not turn later repeats into free lookups, then prints calls, median and 90th-percentile
seconds and fallback reasons per job, and the hours for 1,000 papers at the caps in
backend/graph/things.py.

    python3 scripts/time_things.py --provider ollama --model qwen3:4b-instruct --aspect-seconds-per-paper 40

Run it on the machine and model the reader will use. If the total is over 24 hours, lower
PASSAGES_PER_PAPER and DESCRIBE_PER_PAPER in backend/graph/things.py first.
"""

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.clerk import Clerk  # noqa: E402
from backend.graph import jobs, things  # noqa: E402
from eval_clerk import manager  # noqa: E402

FIXTURES = ROOT / "backend" / "tests" / "fixtures" / "clerk_eval.json"
TARGET_HOURS = 24
# job name, the job, the fixture key, and how a case becomes the job's input
JOBS = (
    ("pick_mentions", jobs.PICK_MENTIONS, lambda c: jobs.pick_mentions_input(c["passage"], c["kinds"])),
    ("describe_mention", jobs.DESCRIBE_MENTION, lambda c: jobs.describe_mention_input(c["phrase"], c["passage"])),
    ("same_thing", jobs.SAME_THING, lambda c: jobs.same_thing_input(c["kind"], c["anchor"], c["others"])),
    ("kind_of", jobs.KIND_OF, lambda c: jobs.kind_of_input(c["kind"], c["mention"], c["candidates"])),
)


def calls_per_paper() -> dict:
    return {"pick_mentions": things.PASSAGES_PER_PAPER, "describe_mention": things.DESCRIBE_PER_PAPER,
            "same_thing": things.SAME_CHECKS_PER_PAPER, "kind_of": things.KIND_OF_PER_PAPER}


def project(seconds: dict, papers: int = 1000, aspect_seconds_per_paper: float = 0.0) -> float:
    """Hours to build `papers` papers, from each job's median seconds per call and the aspect step's seconds per paper."""
    return (sum(n * seconds[job] for job, n in calls_per_paper().items()) + aspect_seconds_per_paper) * papers / 3600


def run(args):
    fx = json.loads(FIXTURES.read_text())
    medians = {}
    for name, job, make in JOBS:
        seconds, reasons, lost, calls = [], Counter(), 0.0, 0
        for _ in range(args.repeat):
            clerk = Clerk(manager(args))
            clerk.allow_cloud = True  # running against a cloud model is the reader's explicit choice
            if not clerk.available():
                sys.exit(f"No model available for {clerk.model() or 'the given provider'}; check the provider settings.")
            for case in fx[name]:
                result = clerk.run(job, make(case), timeout=args.timeout)
                calls += 1
                if result.source == "model":
                    seconds.append(result.ms / 1000)
                else:
                    reasons[result.reason] += 1
                    lost += result.ms / 1000  # a timeout still costs its wait
        seconds.sort()
        medians[name] = statistics.median(seconds) if seconds else 0.0
        p90 = seconds[min(len(seconds) - 1, int(0.9 * len(seconds)))] if seconds else 0.0
        print(f"{name:17} calls {len(seconds):4}  median {medians[name]:6.2f} s  p90 {p90:6.2f} s  fallbacks {dict(reasons) or 'none'}  fallback time {lost:.1f} s")
        failed = sum(n for r, n in reasons.items() if not r.startswith("not_needed"))
        if failed > 0.1 * calls:  # the projection counts only answered calls, so it is optimistic here
            print(f"  WARNING: {failed} of {calls} {name} calls fell back; the projection below is too low while the model struggles")
    print("\nCalls per paper at the caps: " + ", ".join(f"{n} {job}" for job, n in calls_per_paper().items()))
    for label, extra in (("without", 0.0), ("with", args.aspect_seconds_per_paper)):
        if extra or label == "without":
            hours = project(medians, aspect_seconds_per_paper=extra)
            print(f"1,000 papers {label} the aspect step: {hours:.1f} h ({'fits' if hours <= TARGET_HOURS else 'over'} the {TARGET_HOURS} h target)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", default="ollama")
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--api-key")
    parser.add_argument("--profile", action="store_true", help="use the active profile's provider and model")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=None, help="seconds per call; by default each job's own limit, as the app uses")
    parser.add_argument("--aspect-seconds-per-paper", type=float, default=0.0, help="the model-steps timing, to add to the total")
    run(parser.parse_args())
