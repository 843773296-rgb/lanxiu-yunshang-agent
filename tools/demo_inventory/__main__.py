"""python3 -B -m tools.demo_inventory"""
from contextlib import closing
from datetime import timedelta
import json

from .example import START, sample, step


def main():
    with closing(sample()) as db:
        days = [step(db, START + timedelta(days=n)) for n in (0, 4, 7, 10)]
        print(json.dumps(days, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
