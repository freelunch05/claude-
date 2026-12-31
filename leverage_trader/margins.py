"""1계약의 위탁증거금(처음 주문할 때 필요한 돈)과 유지증거금.

키움 홈페이지의 증거금표가 쓰는 조회를 그대로 쓴다. 로그인이 필요 없고 계좌 정보는 보내지 않는다.
같은 페이지에 글로 적힌 주식선물 표는 갱신이 늦어 쓰지 않는다.
"""
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

URL = "https://www.kiwoom.com/h/help/fee/SGetFofuopFeeInfoAjax"
GROUPS = ("SSF", "INT")  # 개별주식선물, 금리선물

# 2026년 12월 31일에 받은 값. 한 번도 조회하지 못했을 때만 쓴다.
DEFAULT = {
    "SNVDA": (3926, 3569), "XNVDA": (393, 357), "STSLA": (8116, 7378), "XTSLA": (812, 738),
    "SAAPL": (5593, 5085), "XAAPL": (559, 509), "SMSFT": (7766, 7060), "XMSFT": (777, 706),
    "SMETA": (11727, 10661), "XMETA": (1137, 1034), "SAMZN": (4367, 3970), "XAMZN": (436, 397),
    "SAMD0": (14256, 12960), "XAMD0": (1426, 1296), "SGOOG": (4840, 4400), "XGOOG": (484, 440),
    "SANT0": (5095, 4632), "XANT0": (510, 464), "ZT": (1320, 1200), "ZF": (1375, 1250),
    "ZN": (2062, 1875), "ZB": (4070, 3700), "UB": (5665, 5150),
}


def parse(raw):
    """({품목코드: (위탁, 유지, 이름)}, 다음 쪽 표시 또는 None). 달러가 아닌 품목은 뺀다."""
    data = json.loads(raw)["rslt"]
    found = {}
    for row in data["g1"]:
        initial, maintenance = float(row["trst_profa"]), float(row["mntn_profa"])
        if row["crnc_code"] == "USD" and 0 < maintenance <= initial <= maintenance * 1.5:
            name = row["drv_artc_nm"].removeprefix("M ").removesuffix(" 선물")
            found[row["drv_artc_code"]] = (initial, maintenance, name)
    return found, data["next_data"] if data["cont_gubn"] == "Y" else None


def fetch_margins():
    """전체 증거금표. 일부라도 못 받으면 옛 값과 섞이지 않게 None."""
    table = {}
    try:
        for group in GROUPS:
            more, position = "N", "0"
            for _ in range(20):
                body = urlencode({"drv_artc_tp": group, "cont_gubn": more, "next_data": position})
                request = Request(URL, body.encode(), {"User-Agent": "Mozilla/5.0"})
                with urlopen(request, timeout=15) as response:
                    found, position = parse(response.read())
                table.update(found)
                if position is None:
                    break
                more = "Y"
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return table if "ZB" in table and "SNVDA" in table else None
