"""CME 거래소(유지) 증거금으로 본주 레버리지를 정수로 구한다."""
from decimal import Decimal

# 본주 1계약(100주) 증거금, 달러. 2026년 12월 웹 검색에 나온 공개값이라 최신이 아닐 수 있고,
# 화면에서 고치면 고친 값을 쓴다. CME 사이트가 자동 접속을 받지 않아 자동 갱신은 하지 않는다.
CME_MARGIN = {
    # TradeStation 증거금표의 유지증거금
    "NVDA": 3575, "TSLA": 7319, "AAPL": 4894, "MSFT": 7165, "META": 9693,
    # 키움 증거금표의 유지증거금 (AMD는 마이크로 809의 10배)
    "AMZN": 3504, "AMD": 8090,
    # Finance Magnates 기사(CME 증거금표 인용)
    "ANT": 4683,
}


def whole_leverage(price, margin):
    """계약 금액 / 증거금을 정수로 내린다. 규정상 최소 증거금이 15%라 6배를 넘지 않는다."""
    return min(max(int(price * 100 / Decimal(margin)), 1), 6)
