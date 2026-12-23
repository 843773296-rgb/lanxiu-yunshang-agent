"""接待记录原 advisor 列存的是顾问工号。只改列名，不改工号和授权内容。
未接入接待明细的库没有此表。新表由 visit_profile.ensure 直接使用 advisor_no。
"""


def up(c):
    cols = {row[1] for row in c.execute("PRAGMA table_info(visit_record)")}
    if not cols or "advisor_no" in cols:
        return
    if "advisor" not in cols:
        raise ValueError("接待记录缺少顾问工号，无法升级")
    c.execute("ALTER TABLE visit_record RENAME COLUMN advisor TO advisor_no")
