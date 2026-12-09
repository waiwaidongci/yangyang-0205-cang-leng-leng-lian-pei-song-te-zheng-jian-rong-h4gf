"""仓口复核（gate review）兼容模块名，主实现见 :mod:`domain.gate`。"""
from domain.gate import *  # noqa: F401,F403
from domain import gate as _gate

for _name in getattr(_gate, "__all__", []):
    globals()[_name] = getattr(_gate, _name)

review_inbox = _gate.inbox
review_next_claimable = _gate.next_claimable
review_claim_next = _gate.claim_next
review_confirm = _gate.confirm
