"""In-memory test fixtures from the existing regression only, no shop database."""
from test_plan import Plan, json, MANAGER
result={}
for key in ['planned','pending','confirmed','manager']:
    case=Plan()
    try:
        case.setUp()
        case.plan(due='2026-12-18 17:00')
        if key!='planned':case.book(status='待确认' if key=='pending' else '已预约')
        board=case.board(MANAGER) if key=='manager' else case.board()
        cards=case.chat('顾客号C1' if key=='planned' else '离店预约核查')[1]
        result[key]=dict(board=board,cards=cards)
    finally:case.doCleanups()
from test_journey import Flow,chat,CASES
for name in CASES:
    f=Flow()
    try:
        row=f.run_case(name);b=f.read()
        result[name]=dict(board=b,cards=chat.select(b,chat.intent('复访进展'),f.me,'business')[1],base=row['id'])
    finally:f.doCleanups()
print(json.dumps(result,ensure_ascii=False))
