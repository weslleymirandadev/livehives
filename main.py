#!/usr/bin/env python3
import argparse
from src import AppUI


def main():
    parser = argparse.ArgumentParser(prog="livehives",
                                     description="Forensic Windows Registry Hive Analyzer")
    parser.add_argument("hive", nargs="?", help="Hive file to load on startup")
    args = parser.parse_args()

    ui = AppUI(title="livehives")

    try:
        if args.hive:
            ui._hive.load(args.hive)
            ui._fb.push_notice(f"Hive carregada: {args.hive}", "class:msg-success")
        ui.run()
    except (KeyboardInterrupt, EOFError):
        pass


if __name__ == "__main__":
    main()
