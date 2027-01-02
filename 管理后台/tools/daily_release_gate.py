"""日报发布前置检查。仅通过传入的调用方读写，不处理审批和重试。"""
from uuid import uuid4


class 发布中止(Exception):
    pass


def 读取生产修订(请求, 地址):
    状态, 结果 = 请求("GET", 地址)
    if 状态 != 200 or not isinstance(结果, dict):
        raise 发布中止("无法读取环境绑定，请核对当前项目和版本。")
    环境 = 结果.get("各环境")
    生产 = 环境.get("production") if isinstance(环境, dict) else None
    if not isinstance(生产, dict) or "revision" not in 生产:
        raise 发布中止("缺少生产环境修订信息。")
    修订 = 生产["revision"]
    if 修订 is None and not 生产.get("绑定id") and not 生产.get("版本id") and not 生产.get("清单id"):
        return 0
    if type(修订) is not int or 修订 <= 0:
        raise 发布中止("当前生产绑定状态不明确，请在版本与发布页核对。")
    标识 = 生产.get("绑定id")
    if type(标识) is not str or not 标识.strip():
        raise 发布中止("缺少当前环境绑定编号，请重新核对。")
    return 修订, 标识


def 提交一次(请求, 地址, 版本, 修订):
    条件 = {"版本id": 版本, "环境": "production"}
    if not 版本:
        raise 发布中止("缺少有效版本。")
    if type(修订) is int and 修订 == 0:
        条件["环境revision"] = 0
    elif (type(修订) is tuple and len(修订) == 2 and type(修订[0]) is int and 修订[0] > 0
          and type(修订[1]) is str and 修订[1].strip()):
        条件.update({"环境revision": 修订[0], "绑定id": 修订[1]})
    else:
        raise 发布中止("缺少明确的环境确认条件。")
    码, 回执 = 请求("POST", 地址, 体=条件, 头={"Idempotency-Key": str(uuid4())})
    if 码 == 409:
        raise 发布中止("环境发生变化或请求冲突。请刷新核对，未自动重试。")
    if 码 == 422:
        raise 发布中止("发布被拦截，请在版本与发布页查看原因。审批由授权审核人独立完成。")
    if (码 != 202 or not isinstance(回执, dict) or 回执.get("版本id") != 版本
            or 回执.get("环境") != "production" or not 回执.get("清单id")):
        raise 发布中止("发布结果待核实，请先核对生效清单，未继续设置定时。")
    return 回执["清单id"]
