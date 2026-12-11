"""``python3 -m loadreturn.change_order`` 入口，等价于 ``python3 -m loadreturn.order``。"""
from .order import main

if __name__ == '__main__':
    raise SystemExit(main())
