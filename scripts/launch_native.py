"""Gateway 内から継承した所有者ソケットがある場合だけ起動する。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hermes_plugin.native import main

if __name__ == "__main__":
    raise SystemExit(main())
