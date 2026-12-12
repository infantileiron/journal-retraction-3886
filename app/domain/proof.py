"""清样留白签校对规则（纯函数，无数据库 IO）。

每张留白签印一个 DOI，校对要确认该号在本期查不到出处：

- 号未收入目录：查无出处，可证实留白无误，计入“已核”。
- 号有论文登记，但论文所引公报缺卷：出处暂不可判定，挂“待查”。
  别的论文缺卷与本签无关，不妨碍给本签结论。
- 公报补卷到馆后能查到出处：留白不成立，退回改字；
  既不算已核，也不再挂待查。
"""

from .editorial import normalize_doi

VERIFIED = "verified"      # 已核：证实留白无误
PENDING = "pending"        # 待查：公报缺卷，无法判定
RETURNED = "returned"      # 退回改字：补卷后查到出处

PRINT_OPINIONS = ("本期付印", "等卷合印")


def clean_doi(value):
    """规范化并校验 DOI，非法值抛 ValueError。"""
    if not isinstance(value, str):
        raise ValueError("DOI must be a string")
    doi = normalize_doi(value.strip())
    if doi is None:
        raise ValueError("invalid DOI on proof slip")
    return doi


def verify_slip(registered, volume_arrived):
    """按目录登记状态与公报卷册是否到馆判定单签结论。"""
    if registered:
        # 有论文登记：卷到馆即查到出处，留白不成立；缺卷则无法判定。
        return RETURNED if volume_arrived else PENDING
    # 未收入目录：本期确实查无出处，留白无误。
    return VERIFIED


def build_batch(slips):
    """校验一批签并返回规范化、带序号的签列表。

    每项形如 {"doi": str, "registered": bool, "volume_arrived": bool}。
    缺省 volume_arrived=False（未到馆）。DOI 不可重复。
    """
    if not isinstance(slips, list) or not slips:
        raise ValueError("a proof batch needs at least one slip")
    if len(slips) > 2000:
        raise ValueError("proof batch is larger than 2000 slips")
    normalized = []
    seen = set()
    for index, item in enumerate(slips, start=1):
        if not isinstance(item, dict):
            raise ValueError("each proof slip must be an object")
        doi = clean_doi(item.get("doi"))
        if doi in seen:
            raise ValueError("duplicate DOI in proof batch")
        seen.add(doi)
        registered = item.get("registered")
        if type(registered) is not bool:
            raise ValueError("registered must be boolean")
        volume_arrived = item.get("volume_arrived", False)
        if type(volume_arrived) is not bool:
            raise ValueError("volume_arrived must be boolean")
        if not registered and volume_arrived:
            raise ValueError("an unregistered DOI cannot cite an arrived volume")
        normalized.append({"doi": doi, "sequence": index, "registered": registered,
                           "volume_arrived": volume_arrived,
                           "status": verify_slip(registered, volume_arrived)})
    return normalized


def summarize(slips):
    """从一批已规范化的签汇总签发单数据。

    已核只计可证实留白无误的签；待查栏列出每个因缺卷无法判定的 DOI；
    补卷后查到出处的签退回改字，两边都不计。
    """
    verified, pending, returned = [], [], []
    for slip in slips:
        status = slip["status"] if "status" in slip else verify_slip(
            slip["registered"], slip["volume_arrived"])
        if status == VERIFIED:
            verified.append(slip["doi"])
        elif status == PENDING:
            pending.append(slip["doi"])
        else:
            returned.append(slip["doi"])
    return {"total": len(slips), "verified_count": len(verified),
            "pending_dois": sorted(pending), "returned_dois": sorted(returned)}


def opinion_text(value):
    """校验付印意见。"""
    if value not in PRINT_OPINIONS:
        raise ValueError("print opinion must be one of %r" % (PRINT_OPINIONS,))
    return value
