#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""录音接进业务流程的检查 —— 上传 → 排队 → 转写 → 分说话人 → 挂到客户名下 → 商机判断读得到。

**不跑 whisper、不调模型**:转写和模型分人都注入假的(CI 上两样都没有,
「依赖外部状态的检查放进门禁会变成随机拦路」)。验的是**我们自己的逻辑**:

  ① 双声道按声道分:左 → 顾问、右 → 客户,分不清的标「未分」
  ② 单声道交给模型分:答得对就收;**行数对不上 / 没跑通 → 整通标「未分」**;某一行标签不对、
     或拆开的几段拼回去和原行对不上 → 只那一行「未分」(未分的行不算客户说的,规则层读不到)
  ③ 任何一步失败都落「失败 + 原因」,不留在「转写中」(「还在转」和「早就崩了」长得一样)
  ④ 上传:没登录拒、外店客户拒、沟通方式不在 D7 那三种里拒、空文件拒
  ⑤ 接上商机:模型分的逐字稿,规则层读得到客户的话;**未分的,规则层报「说话人没标」而不是「没商机」**
  ⑥ 整理一通的返回里带着「说话人怎么分的」—— 「声道分的」和「模型猜的」在逐字稿里长得一模一样

全部在库副本上跑,不碰主库。
"""
from contextlib import closing   # ← 连接要显式关:sqlite3 的 with 只管事务,不关连接(2026-10-29)
import json, os, shutil, sqlite3, sys, tempfile, wave, array

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys_db
if HERE not in _sys_db.path: _sys_db.path.append(HERE)
from dbpath import 路径 as _库路径   # 11-28 库路径单源第 28 批:拷副本的源走 backend/dbpath(不设 LANXIU_DB 时仍是真库)
sys.path[:0] = [HERE, os.path.join(HERE, "..", "knowledge")]
import asr

G, R, D = "\033[32m", "\033[31m", "\033[0m"

# ── 咬合记录 ──────────────────────────────────────────────────────────
咬合 = [
    ("串音也算在说话(另一边不是静音就不认这一边在说)", "串音压不过真说话的那边"),
    ("把左右声道对调(`左声道是 = \"顾问\"` 改成 `\"客户\"`)", "双声道:左边是顾问、右边是客户"),
    ("模型分人不验形状(长度不对也收)", "模型答的行数和段数对不上 → 整通标未分"),
    ("转写失败不落库(except 里不写「失败」)", "转写抛错 → 状态落「失败」并写清原因"),
    ("上传不核门店", "外店客户的录音传不上"),
    ("上传不记同意依据", "上传那一刻记下同意依据"),
    ("处理() 里有一处没注入假纠错(去掉一个 `纠错call=不纠`)", "整个检查一次真模型都没调"),
    ("拆行不核对原文(拼回去对不上也收)", "拆开的几段拼回去和原行对不上"),
    ("未核验的也自动改(`(改 if (o, n) in 已核验 else 建议)` 改成全进「改」)", "没核验过的(香芸砂 → 香云纱)→ 只作建议"),
    ("采纳不按位置、全局替换", "采纳第一条 → 只改那一个位置"),
    ("采纳不核原稿指纹", "原稿变过了 → 旧建议不能再采纳"),
    ("纠错不核词表(`if n not in 全:` 那一支去掉)", "改成的不是行业词 → 不改"),
    ("纠错不留原稿(raw_text 写成纠过的稿)", "落库:核验过的改了、没核验的没改,**原稿留着**"),
    ("转写完不挂商机(`_os.从转写建(c, audio_id)` 删掉)", "转写完成后规则层判出商机"),
]

坏 = 0


def ck(名, ok, n, 说明=""):
    global 坏
    if n == 0:
        print(f"  {R}❌{D} {名} —— **没扫到东西**,不是通过"); 坏 += 1; return
    print(f"  {G + '✅' + D if ok else R + '❌' + D} {名}(验了 {n} 个){'' if ok else '  ' + str(说明)}")
    坏 += 0 if ok else 1


def 假返回(文本):
    return lambda 行: {"content": [{"type": "text", "text": 文本}]}


不纠 = 假返回("[]")       # 门禁里**不许真调模型**:纠错一律注入假的


def 造wav(path, 声道):
    with wave.open(path, "w") as w:
        w.setnchannels(声道); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(array.array("h", [0] * 1600 * 声道).tobytes())


def main():
    # **门禁里一次真模型都不许调**。把唯一发请求口换成「调一次记一笔」:
    # 分人 / 纠错没跑通会被吞成「未分 / 没纠」,所以不能指望它自己报错 —— 记下来、最后对账
    sys.path.insert(0, os.path.join(HERE, "..", "agent"))
    import v1
    真调 = []
    def 记一笔(*a, **k):
        真调.append(k.get("purpose") or "?"); raise RuntimeError("门禁里不许调真模型")
    v1.call = 记一笔
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "lanxiu.db")
    shutil.copy(_库路径(), db)
    c = sqlite3.connect(db); asr.建表(c); c.commit()
    客户 = c.execute("SELECT id, shop FROM customer WHERE shop IS NOT NULL ORDER BY id LIMIT 1").fetchone()
    外店 = c.execute("SELECT id FROM customer WHERE shop IS NOT NULL AND shop<>? ORDER BY id LIMIT 1", (客户[1],)).fetchone()
    c.close()

    print("\n\033[1m▸ 分说话人\033[0m")
    段 = [(0, "您好,想看点什么?", "0"), (900, "我想要月白色的马面裙。", "1"), (2000, "嗯。", "?")]
    行 = asr.按声道成行(段)
    ck("双声道:左边是顾问、右边是客户", [w for w, _ in 行] == ["顾问", "客户", "未分"], len(行), str(行))
    # 双声道切轮次:造一段 0–1 秒左边说(右边串进 1/4 音量)、1.5–2.5 秒右边说的录音
    import math
    p = os.path.join(tmp, "轮次.wav")
    帧 = array.array("h")
    for k in range(16000 * 3):
        t = k / 16000; 声 = int(8000 * math.sin(2 * math.pi * 220 * t))
        左, 右 = (声, 声 // 4) if t < 1.0 else ((0, 声) if 1.5 <= t < 2.5 else (0, 0))
        帧.append(左); 帧.append(右)
    with wave.open(p, "w") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(16000); w.writeframes(帧.tobytes())
    轮 = asr.按声道切轮次(p)
    ck("双声道按两边音量切轮次:串音压不过真说话的那边,切出两轮、各归一边",
       [x[2] for x in 轮] == ["0", "1"] and abs(轮[0][0]) <= 60 and abs(轮[1][0] - 1500) <= 60, len(轮) or 1, str(轮))
    ck("相邻同一个人的段并成一行", asr.成稿([("客户", "我想要"), ("客户", "月白的。"), ("顾问", "好。")])
       == "客户:我想要月白的。\n顾问:好。", 1)
    单 = [(0, "您好,想看点什么?", None), (900, "我想要月白色的马面裙。", None)]
    行, 方式 = asr.模型分人(单, call=假返回('["顾问","客户"]'))
    ck("单声道:模型答得对就收,标「模型」", 方式 == "模型" and [w for w, _ in 行] == ["顾问", "客户"], 1, f"{方式} {行}")
    混 = [(0, "您好想看点什么?", None), (900, "接篮是什么意思?就是下面那个装饰的边。", None)]
    行, 方式 = asr.模型分人(混, call=假返回('["顾问", [["客户","接篮是什么意思?"],["顾问","就是下面那个装饰的边。"]]]'))
    ck("一行混了两个人:拆开的几段拼回去和原行一样 → 拆开收(真跑见过模型主动拆)",
       方式 == "模型" and [w for w, _ in 行] == ["顾问", "客户", "顾问"], 1, f"{方式} {行}")
    行, 方式 = asr.模型分人(混, call=假返回('["顾问", [["客户","接篮是什么"],["顾问","我编的一句"]]]'))
    ck("拆开的几段拼回去和原行对不上 → 只这一行标未分,别的行照收",
       [w for w, _ in 行] == ["顾问", "未分"], 1, f"{方式} {行}")
    行, 方式 = asr.模型分人(单, call=假返回('["顾问"]'))
    ck("模型答的行数和段数对不上 → 整通标未分", 方式.startswith("未分") and all(w == "未分" for w, _ in 行), 1, 方式)
    行, 方式 = asr.模型分人(单, call=假返回('["顾问","店员"]'))
    ck("模型给某一行标了「顾问 / 客户」以外的标签 → 那一行标未分(不会被当成客户的话)",
       [w for w, _ in 行] == ["顾问", "未分"], 1, f"{方式} {行}")
    def 崩(行): raise TimeoutError("超时")
    行, 方式 = asr.模型分人(单, call=崩)
    ck("模型没跑通 → 整通标未分,并写清是没跑通", 方式.startswith("未分") and "没跑通" in 方式, 1, 方式)

    print("\n\033[1m▸ 一通录音从排队走到完成 / 失败\033[0m")
    import datetime as _d
    def 入(aid, 声道):
        p = os.path.join(tmp, aid + ".wav"); 造wav(p, 声道)
        with closing(sqlite3.connect(db)) as k, k:
            k.execute("INSERT INTO call_audio(id, customer_id, path, source, created, channel, status)"
                      " VALUES(?,?,?,?,?,?,?)", (aid, 客户[0], p, "真实录音", _d.date.today().isoformat(), "电话", "排队"))
    状态 = lambda aid: sqlite3.connect(db).execute(
        "SELECT a.status, a.fail_reason, t.speaker_src, t.text FROM call_audio a "
        "LEFT JOIN call_transcript t ON t.audio_id=a.id WHERE a.id=?", (aid,)).fetchone()
    入("CA-T1", 2)
    asr.处理("CA-T1", db=db, 纠错call=不纠, 转写=lambda p, 双: 段[:2])
    s = 状态("CA-T1")
    ck("双声道录音 → 完成,说话人按声道分", s[0] == "完成" and s[2] == "声道" and s[3].startswith("顾问:"), 1, str(s))
    入("CA-T2", 1)
    asr.处理("CA-T2", db=db, 纠错call=不纠, 转写=lambda p, 双: 单, call=假返回('["顾问","客户"]'))
    s = 状态("CA-T2")
    ck("单声道录音 → 完成,说话人标「模型」", s[0] == "完成" and s[2] == "模型", 1, str(s))
    入("CA-T3", 1)
    def 转崩(p, 双): raise RuntimeError("whisper 退出码 1")
    asr.处理("CA-T3", db=db, 纠错call=不纠, 转写=转崩)
    s = 状态("CA-T3")
    ck("转写抛错 → 状态落「失败」并写清原因", s[0] == "失败" and "退出码" in (s[1] or ""), 1, str(s))
    入("CA-T4", 1)
    asr.处理("CA-T4", db=db, 纠错call=不纠, 转写=lambda p, 双: [])
    s = 状态("CA-T4")
    ck("转出来是空的 → 失败,不当成「没人说话」", s[0] == "失败" and "空" in (s[1] or ""), 1, str(s))

    print("\n\033[1m▸ 同音纠错:模型指出,规则把关,**只有核验过的词对才自动改**(用户 10-04 定)\033[0m")
    稿 = "客户:我想要克斯的,香芸砂也行。\n顾问:好的,我们这个装种的。\n客户:那个接栏好看,香芸砂再看看。"
    建议 = ('[{"原":"克斯","改":"缂丝","原读音":"ke si","改读音":"kè sī"},'
           '{"原":"香芸砂","改":"香云纱","原读音":"xiang yun sha","改读音":"xiang yun sha"},'
           '{"原":"装种","改":"装逼","原读音":"zhuang zhong","改读音":"zhuang bi"},'
           '{"原":"齐兄","改":"齐胸襦裙","原读音":"qi xiong","改读音":"qi xiong ru qun"},'
           '{"原":"不存在","改":"妆花","原读音":"bu cun zai","改读音":"zhuang hua"},'
           '{"原":"装种","改":"装钟","原读音":"zhuang zhong","改读音":"zhuang zhong"}]')
    词 = ["缂丝", "香云纱", "齐胸襦裙", "妆花", "镶边"]
    结 = asr.同音纠错(稿, call=假返回(建议), 词表=词, 已核验={("克斯", "缂丝")})
    新, 改, 议, 拒 = 结["稿"], 结["改"], 结["建议"], 结["拒"]
    ck("核验过的词对(克斯 → 缂丝)→ 自动改", "缂丝" in 新 and any(x["原"] == "克斯" for x in 改), 1, str(改))
    ck("没核验过的(香芸砂 → 香云纱)→ 只作建议,原文不动", "香芸砂" in 新 and "香云纱" not in 新
       and sum(x["原"] == "香芸砂" for x in 议) == 2, 1, str(议))
    ck("同一个词出现两处 → 两条建议、各记各的位置", len({x["位置"] for x in 议 if x["原"] == "香芸砂"}) == 2, 1, str(议))
    # 「装钟」读音和「装种」一样 —— 只有词表这道闸拦得住它
    ck("改成的不是行业词 → 不改(读音一样也不改;真跑见过「装种 → 装逼」)",
       "装种" in 新 and any(x[1] == "装钟" for x in 拒), 1, str(拒))
    ck("字数对不上 → 不改", any(x[0] == "齐兄" for x in 拒), 1, str(拒))
    ck("稿子里没有那个写法 → 不改", any(x[0] == "不存在" for x in 拒) and "妆花" not in 新, 1, str(拒))
    结2 = asr.同音纠错(稿, call=假返回('[{"原":"接栏","改":"镶边","原读音":"jie lan","改读音":"xiang bian"}]'), 词表=词, 已核验=set())
    ck("同义不同音(接栏 → 镶边,读音照实报)→ 拒", any(x[0] == "接栏" for x in 结2["拒"]), 1, str(结2["拒"]))
    结3 = asr.同音纠错(稿, call=假返回('[{"原":"接栏","改":"镶边","原读音":"xiang bian","改读音":"xiang bian"}]'), 词表=词, 已核验=set())
    ck("**模型伪造了相同读音** → 不当成独立同音校验通过:原文不动,只是一条待核对的建议",
       "接栏" in 结3["稿"] and not 结3["改"] and any(x["原"] == "接栏" for x in 结3["建议"]), 1, str(结3))
    _, 叠 = asr.按位置替换("我想要克斯的", [{"原": "克斯", "改": "缂丝", "位置": 3}, {"原": "斯的", "改": "丝的", "位置": 4}])
    ck("两条替换重叠 → 后一条那个位置已经不是原字,不叠着改", len(叠) == 1, 1, str(叠))

    入("CA-T5", 1)
    with closing(sqlite3.connect(db)) as k0, k0:
        asr.核验词对(k0, "克斯", "缂丝", "测", "检查用")
    asr.处理("CA-T5", db=db, 转写=lambda p, 双: [(0, "我想要克斯的,香芸砂也行,香芸砂便宜吗。", None)], call=假返回('["客户"]'),
            纠错call=假返回('[{"原":"克斯","改":"缂丝","原读音":"ke si","改读音":"ke si"},'
                          '{"原":"香芸砂","改":"香云纱","原读音":"xiang yun sha","改读音":"xiang yun sha"}]'))
    k = sqlite3.connect(db)
    读 = lambda: k.execute("SELECT text, raw_text, fixes FROM call_transcript WHERE audio_id='CA-T5'").fetchone()
    t, raw, fx = 读()
    ck("落库:核验过的改了、没核验的没改,**原稿留着**,改了哪几处 / 建议了哪几处都记下来",
       "缂丝" in t and "香芸砂" in t and "克斯" in raw and '"建议"' in (fx or ""), 1, f"{t}|{fx}")
    ok, 话 = asr.处理建议(k, "CA-T5", 0, "采纳", "测"); k.commit()
    t, raw, fx = 读()
    ck("采纳第一条 → 只改那一个位置(同一个词的另一处不动)", ok and t.count("香云纱") == 1 and t.count("香芸砂") == 1, 1, f"{话}|{t}")
    ok, 话 = asr.处理建议(k, "CA-T5", 0, "采纳", "测")
    ck("同一条不能采纳两次", not ok, 1, 话)
    k.execute("UPDATE call_transcript SET raw_text=raw_text||'(被改过)' WHERE audio_id='CA-T5'"); k.commit()
    ok, 话 = asr.处理建议(k, "CA-T5", 1, "采纳", "测")
    ck("原稿变过了 → 旧建议不能再采纳(按源文本指纹核)", not ok and "原稿变过" in 话, 1, 话)
    ok, 话 = asr.恢复原稿(k, "CA-T5", "测"); k.commit()
    ck("恢复原稿 → 逐字稿回到转写原样", ok and 读()[0] == 读()[1], 1, 话)
    ck("核验词对只收等长的", not asr.核验词对(k, "齐兄", "齐胸襦裙", "测")[0], 1)
    入("CA-T6", 1)
    def 纠崩(稿): raise TimeoutError("超时")
    asr.处理("CA-T6", db=db, 转写=lambda p, 双: [(0, "我想要克斯的。", None)], call=假返回('["客户"]'), 纠错call=纠崩)
    st, t, fx = k.execute("SELECT a.status, t.text, t.fixes FROM call_audio a JOIN call_transcript t ON t.audio_id=a.id "
                          "WHERE a.id='CA-T6'").fetchone()
    ck("纠错没跑通 → 转写照样完成、原稿照落,并记下「没纠」", st == "完成" and "克斯" in t and "没纠" in (fx or ""), 1, f"{st}|{fx}")
    k.close()

    print("\n\033[1m▸ 接上商机:规则层读得到客户的话\033[0m")
    import oppo as KO
    t2 = 状态("CA-T2")[3]
    ck("模型分的逐字稿,规则层取得到客户那几行", "月白" in KO.客户说的(t2) and "想看点什么" not in KO.客户说的(t2), 1, t2)
    k = sqlite3.connect(db)
    商 = k.execute("SELECT o.status, n.quote FROM opportunity o JOIN opportunity_need n ON n.opp_id=o.id "
                   "WHERE o.call_id='CA-T2'").fetchall()
    ck("转写完成后规则层判出商机 → 建一条「待确认」,原话是客户说的那句",
       bool(商) and all(x[0] == "待确认" for x in 商) and any("月白" in x[1] for x in 商), len(商) or 1, str(商))
    ck("转写失败的那通不建商机", not k.execute("SELECT 1 FROM opportunity WHERE call_id='CA-T3'").fetchone(), 1)
    k.close()
    未分稿 = asr.成稿([("未分", "我想要月白色的马面裙。")])
    import opportunity as J
    是, 码, _ = J.判断(未分稿)
    ck("未分的逐字稿 → 规则层报「说话人没标」,不是「没商机」", (not 是) and 码 == "NO_CUSTOMER_LINE", 1, 码)

    print("\n\033[1m▸ 上传入口(管理后台客户页)\033[0m")
    import server, base64
    server.DB = db
    server.录音目录 = os.path.join(tmp, "录音")
    真规整 = asr.规整
    def 假规整(src, dst):       # CI 上没有 afconvert —— 只验我们的逻辑,不验系统工具
        造wav(dst, 1); return dst, 0.1
    asr.规整 = 假规整
    try:
        数 = base64.b64encode(b"RIFF....fake").decode()
        本店员 = dict(no="T1", name="测", role="顾问", shop=客户[1])
        out, code = server.call_upload(None, dict(customer_id=客户[0], channel="电话", data=数), 入队=False)
        ck("没登录 → 拒(401)", code == 401, 1, str(out))
        out, code = server.call_upload(本店员, dict(customer_id=外店[0], channel="电话", data=数), 入队=False)
        ck("外店客户的录音传不上", code == 403, 1, str(out))
        out, code = server.call_upload(本店员, dict(customer_id=客户[0], channel="短信", data=数), 入队=False)
        ck("沟通方式不在「电话 / 上门 / 到店」里 → 拒(业务 D7:群发短信不算沟通)", code == 400, 1, str(out))
        out, code = server.call_upload(本店员, dict(customer_id=客户[0], channel="上门", data=""), 入队=False)
        ck("空文件 → 拒", code == 400, 1, str(out))
        out, code = server.call_upload(本店员, dict(customer_id=客户[0], channel="上门", data=数,
                                                 filename="x.wav"), 入队=False)
        行 = server.rows("SELECT status, channel, uploaded_by, source, consent_basis FROM call_audio WHERE id=?",
                        out.get("id"))
        ck("本店客户的录音收下,落「排队」,记下谁传的、什么方式",
           code == 200 and 行 and 行[0]["status"] == "排队" and 行[0]["channel"] == "上门"
           and 行[0]["uploaded_by"] == "T1" and 行[0]["source"] == "真实录音", 1, f"{code} {out} {行}")
        ck("上传那一刻记下同意依据(业务 D9:不拦,只记是条款接受还是默认同意)",
           bool(行) and (行[0]["consent_basis"] or "").startswith(("条款接受:", "默认同意:")), 1, str(行))
        详 = server.customer_detail(客户[0])
        ck("客户详情里看得到这通录音", any(x["id"] == out.get("id") for x in 详.get("calls") or []), 1)

        # ── 聊天里传录音 → 转完自动走录音跟进(用户 2026-11-03 提、拍「自动走录音跟进」)──
        print("\n\033[1m▸ 聊天里传录音:挂任务、转完接着发起录音跟进、结果落库\033[0m")
        k = sqlite3.connect(db)
        任 = k.execute("SELECT id FROM schedule WHERE customer_id=? LIMIT 1", (客户[0],)).fetchone()
        别任 = k.execute("SELECT id FROM schedule WHERE customer_id IS NOT NULL AND customer_id<>? LIMIT 1",
                         (客户[0],)).fetchone()
        k.close()
        ck("夹具:这位客户有一条任务、别的客户也有一条", bool(任 and 别任), 1, (任, 别任))
        基 = dict(customer_id=客户[0], channel="电话", data=数, filename="x.m4a")
        out, code = server.call_upload(本店员, dict(基, then="随便什么"), 入队=False)
        ck("传完要接着走的不认识 → 拒(400),不收", code == 400, 1, str(out))
        out, code = server.call_upload(本店员, dict(基, then="录音跟进", task_id="没有这条"), 入队=False)
        ck("挂的任务不存在 → 拒(404)", code == 404, 1, str(out))
        if 别任:
            out, code = server.call_upload(本店员, dict(基, then="录音跟进", task_id=别任[0]), 入队=False)
            ck("挂到别的客户的任务上 → 拒(录音会成了别人那条任务的记录)", code == 400, 1, str(out))
        out, code = server.call_upload(本店员, dict(基, then="录音跟进", task_id=任[0] if 任 else None), 入队=False)
        aid = out.get("id")
        行 = server.rows("SELECT then_flow, ref_kind, ref_id, then_result FROM call_audio WHERE id=?", aid)
        ck("收下时记下「转完接着走录音跟进」、挂在那条任务上,还没发起",
           code == 200 and 行 and 行[0]["then_flow"] == "录音跟进" and 行[0]["then_result"] is None
           and (not 任 or (行[0]["ref_kind"] == "schedule" and 行[0]["ref_id"] == 任[0])), 1, f"{out} {行}")

        import json as _j
        def 结果(a):
            v = server.rows("SELECT then_result FROM call_audio WHERE id=?", a)[0]["then_result"]
            return _j.loads(v) if v else None
        调过 = []
        def 假发起(技能, 工号, 输入, 键):
            调过.append((技能, 工号, 输入, 键)); return True, {"运行号": "xr_假", "工作流": "录音跟进", "说明": "已排队"}
        server.录音接着走(aid, 发起=假发起, 接管中=lambda sk: None)
        r = 结果(aid)
        ck("管理后台没开接管 → 不发起,而且**落库说清为什么**(「没发起」和「还没轮到」不能长得一样)",
           r and r["发起了"] is False and "没开接管" in r["为什么"] and not 调过, 1, r)
        with server._conn() as cc:
            cc.execute("UPDATE call_audio SET then_result=NULL WHERE id=?", (aid,))
        server.录音接着走(aid, 发起=假发起, 接管中=lambda sk: {"workflow_id": "wf"})
        r = 结果(aid)
        ck("开了接管 → 以**上传的那个人**发起 call-notes,输入是这通录音和这位客户",
           r and r["发起了"] is True and r["运行号"] == "xr_假" and len(调过) == 1
           and 调过[0][:3] == ("call-notes", "T1", {"call_id": aid, "customer_id": 客户[0]}), 1, (r, 调过))
        server.录音接着走(aid, 发起=假发起, 接管中=lambda sk: {"workflow_id": "wf"})
        ck("走过一次再来(工人重启重跑同一通)→ 不再发第二条", len(调过) == 1, 1, 调过)
        out2, _ = server.call_upload(本店员, dict(基, then="录音跟进"), 入队=False)
        def 炸(*a): raise RuntimeError("管理后台连不上")
        server.录音接着走(out2["id"], 发起=炸, 接管中=lambda sk: {"workflow_id": "wf"})
        r = 结果(out2["id"])
        ck("发起时出错 → 落「没发起」+ 原因,不吞掉", r and r["发起了"] is False and "连不上" in r["为什么"], 1, r)
        out3, _ = server.call_upload(本店员, dict(基), 入队=False)
        server.录音接着走(out3["id"], 发起=假发起, 接管中=lambda sk: {"workflow_id": "wf"})
        ck("没要求接着走的(后台客户页传的)→ 什么都不发", 结果(out3["id"]) is None and len(调过) == 1, 1)

        d, code = server.call_status(本店员, aid)
        ck("问进度:看得到转写状态和「接着走」的结果", code == 200 and d["接着走结果"]["运行号"] == "xr_假", 1, d)
        d, code = server.call_status(dict(本店员, shop="别的店"), aid)
        ck("问进度:别店的人看不到", code == 403, 1, d)
        d, code = server.call_status(None, aid)
        ck("问进度:没登录 → 401", code == 401, 1, d)

        import api
        api.DB = db
        with api.as_user(dict(本店员)):
            卡 = api.offer_call_upload(客户[0], 任[0] if 任 else None)
            外 = api.offer_call_upload(外店[0])
            无 = api.offer_call_upload("C-没有这人")
        ck("聊天工具:本店客户 → 给卡片(客户、任务、三种沟通方式、接着走录音跟进),本身不写",
           (卡.get("卡片") or {}).get("类型") == "录音上传" and 卡["卡片"]["接着走"] == "录音跟进"
           and 卡["卡片"]["沟通方式"] == list(server.沟通方式), 1, 卡)
        ck("聊天工具:外店客户 / 不存在的客户 → 不给按钮,说清为什么", 外.get("error") and 无.get("error"), 1, (外, 无))
    finally:
        asr.规整 = 真规整

    print("\n\033[1m▸ 整理一通:说话人的来路跟着原文走\033[0m")
    import api
    api.DB = db
    with api.as_user(dict(no="HQ", name="总部", role="总部运营")):
        r = api.call_opportunity(call="CA-T2")
    ck("模型分的那通,返回里写明「模型按内容分的」", "模型" in (r.get("说话人怎么分的") or ""), 1, str(r)[:160])

    print("\n\033[1m▸ 门禁不花钱\033[0m")
    ck("整个检查一次真模型都没调(分人、纠错都是注入的假返回)", not 真调, 1, f"调了 {len(真调)} 次:{真调[:3]}")

    shutil.rmtree(tmp, ignore_errors=True)
    print()
    if 坏:
        print(f"{R}❌ 录音接进流程 {坏} 条不过{D}"); return 1
    print(f"{G}✅ 录音接进流程全部符合预期{D}"); return 0


if __name__ == "__main__":
    sys.exit(main())
