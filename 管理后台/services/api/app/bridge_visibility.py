"""桥回执的字段级权限。与项目、门店、运行权限叠加。"""

_状态字段 = ("id", "运行", "步骤", "工具", "状态", "跑法", "created_at", "acked_at", "运行状态", "还在等它吗")
_结论 = frozenset(("等待回执", "读取完成", "读取失败", "未收到读取结果", "结果待核实",
                  "已确认写入", "本次未新增", "业务执行失败", "写入待核实"))


def 有原文权限(me):
    检查 = getattr(me, "看得到原文吗", None)
    return callable(检查) and 检查() is True


def 受限摘要(单):
    """按允许名单重建。避免新加的参数、侧表材料或失败详情自动出现在摘要。"""
    摘要 = {k: 单[k] for k in _状态字段 if k in 单 and type(单[k]) in (str, bool, type(None))}
    摘要.update(原文受限=True, 参数=None, 结果=None, 失败=None)
    说明 = 单.get("业务结果")
    if isinstance(说明, dict):
        结论 = 说明.get("结论")
        if type(结论) is str and 结论 in _结论:
            摘要["业务结果"] = {"结论": 结论}
    return 摘要
