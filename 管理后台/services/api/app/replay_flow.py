"""场景回放的比较口径(12-04,复审 V3 第 5.7 条)—— **纯函数,不碰库、不调模型**;取数 / 发起在 replay_api.py,调判官在 replay_judge.py。

回放 = 拿一条历史运行(源运行)的输入,用**现在的生产版本**再跑一遍:读取类取数喂回当时的返回(数据快照),
写入只演练,人工核对照当时的决定走(用户 12-03 拍)。然后把两次运行摆在一起比 ——「同样的数据,现在这一版做的事和当时一样吗」。

用户拍的(台账一百零九):
  · 比较 = 动作 + 输出里的数字 + **模型判官**,**三样都对上才算「一致」**(12-04);
  · 判官没把握的**单列「没法比」**,不并进一致、也不并进有出入(12-04);
  · 每场景抽 10 条(10 拍脑袋);派单没有历史运行,先用连接测试造样本。

三层各管一件事:
  ① 动作:每一步走没走、走了哪条分支;写入类动作写给谁、写什么(短参数逐项相等;长文字交给 ②③)
  ② 数字:模型写的文字里出现的每个数,当时有现在没有 / 现在多出来的,都列出来
  ③ 判官:两段文字意思是不是一回事(模型判;没判出来 / 演示模型判的 → 没法比)

我定的实现细节(汇报时说;拍脑袋的写成常量):
  · 写入参数里超过 `长文字线` 个字的字符串算「模型写的文字」,不逐字比,走数字 + 判官;
  · 回放这一边因为「没有快照 / 源运行没有那一步的人工决定」停下的 → 没法比;因为「现在取数的参数和当时不一样」停下的 → 有出入;
    别的失败 → 有出入(当时跑成了,现在跑不成);
  · 当时没存全的步骤(输出太长只留了前一段)不比文字,记进「没法比」的原因。
"""
import json
import re
from decimal import Decimal as _D

一致, 有出入, 没法比 = "一致", "有出入", "没法比"
结论们 = (一致, 有出入, 没法比)
每场景条数 = 10        # 用户 12-03 拍 10(拍脑袋)
长文字线 = 30          # 拍脑袋:单号 / 日期 / 人名都短于它;超过的按「模型写的文字」比
没存全标 = "__没存全__"
没快照的码 = ("SNAPSHOT_MISSING", "REPLAY_NO_DECISION")     # 回放这一边停在这两种上 → 没法比(不是现在这一版的错)
参数变了的码 = "REPLAY_READ_ARGS_CHANGED"                    # 现在要取的数据和当时不一样 → 有出入
比文字的步骤 = ("llm", "agent", "extractor", "classifier", "template", "answer")
_不算内容的键 = ("execution_mode", "usage", "用量", "本段用量", "检查点", "actual_model", "尝试", "耗时毫秒")
_数 = re.compile(r"(?<![0-9A-Za-z_.])-?\d[\d,]*(?:\.\d+)?%?")   # 前面是汉字要认(Python 里汉字算 \w,不能用 \b)

判官系统提示 = ("你是一名严格的核对员。下面有同一件事的两份输出:「当时」是历史上那一次的,「现在」是用同样的数据重跑出来的。"
          "判断两份在**业务意思**上是不是一回事:结论、判断、建议的动作、提到的对象是否相同。"
          "措辞、顺序、详略、格式不同不算不一致;结论相反、多出或缺少一条判断 / 建议、对象不同,算不一致。数字是否一致另有程序核对,你不用管。"
          "只输出一个 JSON 对象,不要别的文字:"
          "{\"一致\": true 或 false, \"理由\": \"一两句话,不一致时指出差在哪,引用原话用「」\"}")


判官字数上限 = 6000    # 判官每段只收到前这么多字


def 判官用户消息(源文, 新文):
    return "当时:\n" + str(源文 or "")[:判官字数上限] + "\n\n现在:\n" + str(新文 or "")[:判官字数上限]


def 判官看不全的(文字对):
    """要问判官、而且有一边超过判官字数上限的标签们 —— 判官只看了开头,后面的没比。
    外部复审 V4.0 4.3(12-12):两段 8000 字、只有结尾一句相反(「可以发货」/「禁止发货」),判官收到的是两段一样的开头,
    说「一致」就真给了一致。没看全的不许算一致,单列进「没法比」并写明只比了前多少字。"""
    return [标 for 标, a, b in 文字对
            if (a or "").strip() != (b or "").strip() and max(len(str(a or "")), len(str(b or ""))) > 判官字数上限]


def 解析判官(文本):
    """判官的回答 → (True / False / None, 理由)。看不懂就 None —— **不当成一致,也不当成有出入**。"""
    s = str(文本 or "")
    m = re.search(r"\{.*\}", s, re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or not isinstance(d.get("一致"), bool):
        return None, "判官的回答看不懂(不是带「一致」字段的 JSON):" + s[:120]
    return d["一致"], str(d.get("理由") or "")[:400]


def 取数字(文):
    """文字里的数 → 排好序的列表(去千分位;「48.4」和「48.40」算同一个;带 % 的单算)。日期会拆成几个数,两边同拆,不影响对账。"""
    出 = []
    for m in _数.findall(文 or ""):
        百 = m.endswith("%")
        try:
            v = _D(m.rstrip("%").replace(",", "").rstrip("."))
        except Exception:
            continue
        出.append(format(v.normalize(), "f") + ("%" if 百 else ""))   # 不走 float / :g —— 484078.66 会被 :g 抹成 484079
    return sorted(出)


def 比数字(源文, 新文):
    """→ (当时有现在没有, 现在多出来)。两边都空 = 数字对得上。按个数比(同一个数出现两次,少一次也算)。"""
    a, b = 取数字(源文), 取数字(新文)
    少, 多 = list(a), []
    for x in b:
        if x in 少:
            少.remove(x)
        else:
            多.append(x)
    return 少, 多


def 文字(步):
    """一步里给人看的那段字。→ 字符串 / None(这一步不比文字)/ 没存全标(当时没存全,比不了)。
    认 text / 正文 / 结果;Agent 这类交结构化结果的,拿整份结果(去掉用量这些不算内容的键)当文字。"""
    if (步 or {}).get("kind") not in 比文字的步骤:
        return None
    出 = 步.get("output")
    if not isinstance(出, dict):
        return None
    if 没存全标 in 出:
        return 没存全标
    for k in ("text", "正文", "结果"):
        v = 出.get(k)
        if isinstance(v, str) and v.strip():
            return v
    剩 = {k: v for k, v in 出.items() if k not in _不算内容的键}
    return json.dumps(剩, ensure_ascii=False, sort_keys=True, default=str) if 剩 else None


def 拆写入(参数):
    """写入动作的参数 → (逐项比的那部分, 长文字们)。长文字 = 超过 长文字线 的字符串(模型写的内容),不逐字比。"""
    短, 长 = {}, {}
    for k, v in (参数 or {}).items():
        if isinstance(v, str) and len(v) > 长文字线:
            长[k] = v
        else:
            短[k] = v
    return 短, 长


def _按节点(步们):
    """[{node_id, ...}] → {(node_id, 第几次): 步}。循环里同一步走几次,按次序对。"""
    出, 次 = {}, {}
    for s in 步们:
        if s.get("status") == "skipped":
            continue
        次[s["node_id"]] = 次.get(s["node_id"], 0) + 1
        出[(s["node_id"], 次[s["node_id"]])] = s
    return 出


def 比动作(源步们, 新步们):
    """步 = {node_id, kind, status, branch_key, 写入: (工具名, 参数) 或 None}。→ 出入清单(空 = 动作一致)。
    跳过的步骤不算走过;两边都没走的不提。"""
    出 = []
    甲, 乙 = _按节点(源步们), _按节点(新步们)
    名 = lambda k: f"「{k[0]}」" + (f"第 {k[1]} 次" if k[1] > 1 else "")
    for k in sorted(set(甲) | set(乙)):
        a, b = 甲.get(k), 乙.get(k)
        if a is None or b is None:
            出.append(f"步骤{名(k)}只有{'现在' if a is None else '当时'}走了")
            continue
        if a.get("status") != b.get("status"):
            出.append(f"步骤{名(k)}:当时 {a.get('status')},现在 {b.get('status')}")
            continue
        if (a.get("branch_key") or "") != (b.get("branch_key") or ""):
            出.append(f"步骤{名(k)}:当时走「{a.get('branch_key') or '默认'}」,现在走「{b.get('branch_key') or '默认'}」")
        甲写, 乙写 = a.get("写入"), b.get("写入")
        if 甲写 or 乙写:
            if not (甲写 and 乙写) or 甲写[0] != 乙写[0]:
                出.append(f"步骤{名(k)}的写入动作不一样:当时 {甲写 and 甲写[0]},现在 {乙写 and 乙写[0]}")
                continue
            规 = lambda d: json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)
            甲短, 乙短 = 拆写入(甲写[1])[0], 拆写入(乙写[1])[0]
            if 规(甲短) != 规(乙短):
                差 = sorted(x for x in set(甲短) | set(乙短) if 规(甲短.get(x)) != 规(乙短.get(x)))
                出.append(f"步骤{名(k)}「{甲写[0]}」写的不一样:{'、'.join(差)}(当时 {规({x: 甲短.get(x) for x in 差})[:160]},现在 {规({x: 乙短.get(x) for x in 差})[:160]})")
    return 出


def 文字对们(源步们, 新步们):
    """两边都走了、都有文字的步骤 → [(标签, 源文, 新文)];另返回比不了的原因(当时没存全的)。
    写入动作里的长文字也算一对(标签带参数名)。"""
    对, 比不了 = [], []
    甲, 乙 = _按节点(源步们), _按节点(新步们)
    for k in sorted(set(甲) & set(乙)):
        a, b = 甲[k], 乙[k]
        标 = k[0] + (f"#{k[1]}" if k[1] > 1 else "")
        ta, tb = 文字(a), 文字(b)
        if 没存全标 in (ta, tb):
            比不了.append(f"步骤「{标}」的输出太长,当时只存了前一段,文字比不了")
        elif ta is not None and tb is not None:
            对.append((标, ta, tb))
        if a.get("写入") and b.get("写入") and a["写入"][0] == b["写入"][0]:
            la, lb = 拆写入(a["写入"][1])[1], 拆写入(b["写入"][1])[1]
            for x in sorted(set(la) | set(lb)):
                对.append((f"{标}.{x}", la.get(x) or "", lb.get(x) or ""))
    return 对, 比不了


def 要判官的(文字对):
    """两段一字不差的不用问判官(省一次真调用)。→ 要判的标签们。"""
    return [标 for 标, a, b in 文字对 if (a or "").strip() != (b or "").strip()]


def 判一条(新运行, 动作出入, 文字对, 判官们, 比不了=()):
    """`新运行` = {status, 失败码, 失败说明};`文字对` = 文字对们 的第一项;`判官们` = {标签: (True / False / None, 理由)}(没判的不在里面)。
    → {"结论", "原因": [...], "还在跑": bool}。顺序:还没跑完 → 没快照(没法比)→ 有出入(动作 / 数字 / 判官说变了)→ 判官没判全(没法比)→ 一致。"""
    if 新运行.get("status") not in ("succeeded", "failed", "cancelled", "incomplete"):
        return {"结论": None, "原因": ["回放还没跑完"], "还在跑": True}
    码 = 新运行.get("失败码")
    if 码 in 没快照的码:
        return {"结论": 没法比, "原因": [新运行.get("失败说明") or 码], "还在跑": False}
    因 = []
    if 码 == 参数变了的码:
        因.append(新运行.get("失败说明") or "现在取数的参数和当时不一样")
    elif 新运行.get("status") != "succeeded":
        因.append(f"当时跑成了,现在没跑成({新运行.get('status')}{':' + str(新运行.get('失败说明'))[:200] if 新运行.get('失败说明') else ''})")
    因 += list(动作出入)
    for 标, a, b in 文字对:
        少, 多 = 比数字(a, b)
        if 少 or 多:
            因.append(f"「{标}」里的数字:当时有现在没有 {少[:8]}{'…' if len(少) > 8 else ''};现在多出来 {多[:8]}{'…' if len(多) > 8 else ''}")
    for 标, a, b in 文字对:
        v = 判官们.get(标)
        if v and v[0] is False:
            因.append(f"「{标}」判官认为意思变了:{v[1]}")
    if 因:
        return {"结论": 有出入, "原因": 因, "还在跑": False}
    悬 = [标 for 标 in 要判官的(文字对) if (判官们.get(标) or (None,))[0] is None]
    长 = 判官看不全的(文字对)
    if 长:
        比不了 = list(比不了) + [f"这几段文字超过 {判官字数上限} 字,判官只比了前 {判官字数上限} 字,后面的没比:{'、'.join(长[:6])}"]
    if 悬 or 比不了:
        话 = list(比不了)
        if 悬:
            话.append(f"动作和数字都对得上,但这几段文字判官还没判 / 没判出来:{'、'.join(悬[:6])}")
        return {"结论": 没法比, "原因": 话, "还在跑": False, "等判官": bool(悬) and not 比不了}
    return {"结论": 一致, "原因": [], "还在跑": False}


def 汇总(条们):
    """→ {"一致": n, "有出入": n, "没法比": n, "还在跑": n, "样本": n}。三个数并列,**不合成一个百分比** —— 没法比既不是通过也不是不通过。"""
    出 = {一致: 0, 有出入: 0, 没法比: 0, "还在跑": 0}
    for x in 条们:
        出["还在跑" if x.get("还在跑") else x["结论"]] += 1
    return {**出, "样本": len(条们)}
