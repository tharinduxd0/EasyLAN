"""Application entry point and elevated setup command dispatch."""
import sys
from pathlib import Path

from .core import default_data_dir
from .windows import restore_main, setup_main, sync_shares_main


def main():
    args = sys.argv[1:]
    data = Path(args[args.index("--data") + 1]) if "--data" in args else default_data_dir()
    if "--setup" in args:
        return setup_main(data)
    if "--restore" in args:
        return restore_main(data)
    if "--sync-shares" in args:
        return sync_shares_main(data)
    from .gui import App, tk

    if tk is None:
        print("tkinter is missing. Re-install Python from python.org with 'tcl/tk' enabled.")
        return
    App().run()


if __name__ == "__main__":
    main()
