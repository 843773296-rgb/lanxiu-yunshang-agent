"""把录音任务关联到已读回执，不把转写文本放进待写请求。"""
import hashlib

import workflow_customer


def _valid(value):
    return isinstance(value, str) and bool(value.strip())


def _relevant(card):
    args = card.get("参数")
    return (card.get("状态") == "待执行" and isinstance(args, dict)
            and (card.get("工具") == "写跟进" or (
                card.get("工具") == "assign_task" and args.get("type") == "电话回电")))


def _proof(card, records):
    bad = {"状态": "需重新核对"}
    if len(records) != 1:
        return bad
    call_id, customer, evidence = records[0]
    args = card["参数"]
    if call_id is None and not args.get("call_id") and evidence is None:
        return {"状态": "无关联录音"}
    if not _valid(call_id) or not _valid(customer) or not isinstance(evidence, dict):
        return bad
    transcript = evidence.get("text")
    if (not _valid(transcript) or evidence.get("call_id") != call_id
            or evidence.get("customer_id") != customer):
        return bad
    if card.get("工具") == "写跟进" and not _valid(args.get("内容")):
        return bad
    selected = {"call_id": call_id, "customer_id": customer}
    try:
        workflow_customer.check_write(selected, {"read": evidence}, args)
    except ValueError:
        return bad
    return {"状态": "须复核原文", "录音": call_id, "客户": customer,
            "内容摘要": hashlib.sha256(transcript.encode("utf-8")).hexdigest()}


def attach(connection, project_id, cards):
    selected = [d for d in cards if _relevant(d)]
    if not selected:
        return
    from sqlalchemy import text
    by_run = {d["运行"]: [] for d in selected}
    # 不拿第一个回执顶替其他读操作，不混用其他项目或其他运行的录音。
    rows = connection.execute(text("""
        select r.id, r.input_snapshot->>'call_id', r.input_snapshot->>'customer_id', b.result_output
          from execution_runs r
          left join bridge_calls b on b.project_id=r.project_id and b.execution_run_id=r.id
                          and b.archived_at is null and b.tool_name='取转写' and b.status='已执行'
         where r.project_id=:p and r.archived_at is null and r.id=any(cast(:ids as text[]))
    """), {"p": project_id, "ids": list(by_run)}).all()
    for run_id, call_id, customer, evidence in rows:
        by_run[run_id].append((call_id, customer, evidence))
    for d in selected:
        d["录音核对"] = _proof(d, by_run[d["运行"]])
