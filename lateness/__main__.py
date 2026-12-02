"""Score one morning and write the verdict files."""

import argparse
from pathlib import Path

from lateness.pipeline import DEFAULT_ASOF, format_verdict_table, score_morning, write_outputs
from lateness.record import write_decision_record


def main() -> None:
    parser = argparse.ArgumentParser(description="Score Cityflo route lateness as of a timestamp.")
    parser.add_argument("--data", default="data", help="Directory containing the extract CSVs.")
    parser.add_argument("--asof", default=DEFAULT_ASOF, help="Timezone-aware as-of timestamp.")
    parser.add_argument("--output", default="output", help="Directory for verdict and decision files.")
    args = parser.parse_args()
    score = score_morning(args.data, args.asof)
    write_outputs(score, args.output)
    record = write_decision_record(args.data, args.output, score)
    print(format_verdict_table(score))
    print()
    print(f"Wrote {Path(args.output) / 'verdict.json'}")
    print(f"Wrote {record}")


if __name__ == "__main__":
    main()
