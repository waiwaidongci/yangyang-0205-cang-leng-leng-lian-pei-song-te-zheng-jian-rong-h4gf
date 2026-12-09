"""仓口复核装车建议的兼容入口。

主实现位于 :mod:`domain.gate`；本模块保留 ``gate_review`` 这一业务命名，
直接转出全部公共函数与别名，便于按测试/客户端的既有命名导入。
"""
from domain.gate import *  # noqa: F401,F403
from domain import gate as _gate

for _name in getattr(_gate, "__all__", []):
    globals()[_name] = getattr(_gate, _name)

# 业务化别名。
review_inbox = _gate.inbox
next_claimable_vehicle = _gate.next_claimable
claim_next_vehicle = _gate.claim_next
create_gate_advice = _gate.add_task
confirm_gate_loading = _gate.confirm
gate_register = _gate.register
gate_explain = _gate.explain
