from __future__ import annotations

import argparse
import logging

from . import __version__
from .config import load


def main() -> None:
    p = argparse.ArgumentParser(prog="truma_lc", description="Truma LevelControl -> Venus OS")
    p.add_argument("--config", default="/data/truma-lc/truma-lc.ini")
    p.add_argument("-v", "--verbose", action="count", default=0)
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose > 1 else logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from .service import Service

    Service(load(args.config)).start()


if __name__ == "__main__":
    main()
