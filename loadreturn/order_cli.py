"""``python3 -m loadreturn.order_cli`` 入口，等价于 ``python3 -m loadreturn.order``。"""
from .order import main

if __name__ == '__main__':
    raise SystemExit(main())
