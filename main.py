#!/usr/bin/env python3
import argparse
import sys

from tui import AppUI, Message, Role


def main():
    parser = argparse.ArgumentParser(prog="livehives")
    parser.add_argument("--title", "-t", default="livehives",
                        help="App title shown in the header")
    args = parser.parse_args()

    ui = AppUI(title=args.title)

    # Wire up your backend here:
    #
    # def on_submit(text: str):
    #     ui.set_loading(True)
    #     result = your_backend(text)
    #     ui.set_loading(False)
    #     ui.push_message(Message(Role.APP, result))
    #
    # ui.set_on_submit(on_submit)

    try:
        ui.run()
    except (KeyboardInterrupt, EOFError):
        pass


if __name__ == "__main__":
    main()
