"""Separate explicit trigger for a B-write power cut. The baseline remains fixed."""
from beta_stage_pin import QA, pins

REQUEST = QA / "cut-request"


def requested():
    return pins(REQUEST)


if __name__ == "__main__":
    print(*requested(), sep="\n")
