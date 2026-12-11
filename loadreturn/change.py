"""周期更改单工作流入口（实现见 :mod:`loadreturn.order`）。

可直接运行：

```sh
python3 -m loadreturn.change issue --base examples/arbor-r2.lrq \
    --remeasure examples/arbor-repeat.lrq --ordinal 31 --output cycle31.lrco
python3 -m loadreturn.change apply --order cycle31.lrco \
    --base examples/arbor-r1.lrq --output arbor-r1-cycle31.lrq
```

字节级编程接口：

```python
from loadreturn.change import issue_order_bytes, apply_order_bytes
order = issue_order_bytes(base_lrq, repeat_lrq, 31)
finished = apply_order_bytes(order, r1_lrq)   # 或 r2_lrq
```
"""
from .order import (ORDER_EXT, ORDER_LIMIT, ORDER_FORMAT, ORDER_KIND, Applied,
                    Order, apply_order, apply_order_bytes, canonical_json, coerce_order,
                    cycle_digest, issue_order, issue_order_bytes, main, parse_order,
                    validate_document)

__all__ = ['ORDER_EXT', 'ORDER_LIMIT', 'ORDER_FORMAT', 'ORDER_KIND', 'Applied',
           'Order', 'apply_order', 'apply_order_bytes', 'canonical_json',
           'coerce_order', 'cycle_digest', 'issue_order', 'issue_order_bytes',
           'main', 'parse_order', 'validate_document']

if __name__ == '__main__':
    raise SystemExit(main())
