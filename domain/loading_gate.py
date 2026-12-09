"""仓口复核装车建议的另一个兼容模块名。

主实现位于 :mod:`domain.gate`；本模块转出全部公共函数，使按
``domain.loading_gate`` 命名的测试/客户端同样可用。
"""
from domain.gate import *  # noqa: F401,F403
from domain import gate as _gate

for _name in getattr(_gate, "__all__", []):
    globals()[_name] = getattr(_gate, _name)

loading_gate_inbox = _gate.inbox
loading_gate_next = _gate.next_claimable
loading_gate_claim_next = _gate.claim_next
loading_gate_confirm = _gate.confirm
