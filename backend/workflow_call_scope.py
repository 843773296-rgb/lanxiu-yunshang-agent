"""写入事务内核对录音原件。运行上下文不混入工具参数或业务日志。"""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib


_current = ContextVar("call_write_guard", default=None)


@contextmanager
def scope(card):
    args = card.get("参数") or {}
    tool = card.get("工具")
    protected = tool == "写跟进" or (tool == "assign_task" and args.get("type") == "电话回电")
    active = protected and (card.get("运行") or "录音核对" in card)
    data = (card.get("录音核对"), card.get("办事人澜绣工号"), args.get("call_id")) if active else None
    token = _current.set(data)
    try:
        yield
    finally:
        _current.reset(token)


def _blocked():
    return {"ok": False, "code": "CALL_EVIDENCE_CHANGED",
            "reason": "录音、客户或授权依据缺失或有变，未写入。请重新取原文并人工核对联系意愿。"}


def check(connection, customer, call_id=None):
    current = _current.get()
    if current is None:
        return
    proof, staff, original = current
    if not isinstance(proof, dict):
        return _blocked()
    if proof == {"状态": "无关联录音"} and not original and not call_id:
        return
    audio = proof.get("录音")
    if (proof.get("状态") != "须复核原文" or not audio or not customer
            or proof.get("客户") != customer or not staff
            or (call_id is not None and audio != call_id) or (original and original != audio)):
        return _blocked()
    employee = connection.execute("SELECT role,status FROM staff WHERE no=?", (staff,)).fetchone()
    if not employee or employee[1] != "启用":
        return _blocked()
    if employee[0] != "总部运营":
        import shop_key
        same_shop = getattr(shop_key, "员工客户同店", None)
        if same_shop is None or not same_shop(connection, staff, customer):
            return _blocked()
    sources = connection.execute("""
        SELECT t.text FROM call_audio a JOIN call_transcript t ON t.audio_id=a.id
         JOIN customer u ON u.id=a.customer_id WHERE a.id=? AND u.id=?
    """, (audio, customer)).fetchmany(2)
    if len(sources) != 1 or not isinstance(sources[0][0], str) or not sources[0][0].strip():
        return _blocked()
    if proof.get("内容摘要") != hashlib.sha256(sources[0][0].encode("utf-8")).hexdigest():
        return _blocked()
