"""以图形模式启动 Hola 签到桌面应用。"""

import sys

sys.dont_write_bytecode = True

from hola_checkin import main


if __name__ == "__main__":
    raise SystemExit(main())
