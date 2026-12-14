# -*- coding: utf-8 -*-
"""AI 的权限边界。界面上不再单独展示这组说明，规则写死在这里，改之前想清楚。

只读     引擎只拿得到 ENGINE_FIELDS 里的字段：路径、大小、档位这类信息，
         拿不到文件里的内容。以后接任何模型，给它的数据都必须先过 for_engine()。
只给建议 引擎的输出只能当建议。删除不认引擎的指令，只认两样东西：用户勾选的
         候选 id 和 confirm=yes（见 user_confirmed）。这里没有任何「引擎说能删就删」的入口。
有兜底   保护名单里的路径永远不可删（见 deletable）。扫描时标的 protected 与
         keep 档在删除前会再拦一次，哪个引擎说能删都不算数。
"""

# 只读：允许交给引擎的字段白名单，其余字段一律不给
ENGINE_FIELDS = ("id", "name", "path", "sizeBytes", "tier", "category")

CONFIRM_YES = "yes"


def for_engine(items):
    """把候选项收敛成引擎能看的样子：只留白名单字段，顺带去掉「可删」以外的标记。"""
    out = []
    for it in items or []:
        row = {k: it.get(k) for k in ENGINE_FIELDS if k in it}
        row["protected"] = bool(it.get("protected"))      # 只告诉它「这条不能碰」，不给别的
        out.append(row)
    return out


def user_confirmed(confirm, picked):
    """删除的唯一起点：用户勾了项，并且明确确认过。引擎给的建议不算数。"""
    return (str(confirm or "") == CONFIRM_YES
            and isinstance(picked, list) and len(picked) > 0)


def deletable(it):
    """兜底：保护名单内、或被判为不清理的项，永远不可删。"""
    return not (it.get("protected") or it.get("tier") == "keep")
