"""资产类型、代码与市场统一处理。

场内股票和 ETF 使用 6 位代码；场外基金内部使用 ``OF`` + 6 位代码，
从而避免基金 000001 与股票 000001 在现有唯一约束和行情表中冲突。
"""
from __future__ import annotations

import re
from dataclasses import dataclass


ASSET_TYPES = ("stock", "etf", "fund")
_TYPE_ALIASES = {
    "stock": "stock",
    "股票": "stock",
    "etf": "etf",
    "基金": "fund",
    "fund": "fund",
    "open_fund": "fund",
}
_MARKETS = {"SH", "SZ", "BJ", "OF"}


class AssetCodeError(ValueError):
    """资产代码或类型不合法。"""


@dataclass(frozen=True)
class CanonicalAsset:
    code: str
    display_code: str
    asset_type: str
    market: str


def normalize_asset_type(value: str | None, default: str = "stock") -> str:
    """把前端/API 的资产类型归一为 stock / etf / fund。"""
    raw = str(value or default).strip().lower()
    asset_type = _TYPE_ALIASES.get(raw)
    if asset_type is None:
        raise AssetCodeError("资产类型必须是 stock、etf 或 fund")
    return asset_type


def extract_six_digit_code(raw: str) -> str:
    """从 sh600519、000001.OF 等写法中提取 6 位数字代码。"""
    value = str(raw or "").strip().upper().replace(" ", "")
    match = re.fullmatch(
        r"(?:SH|SZ|BJ|OF)?(\d{6})(?:\.(?:SH|SZ|BJ|OF))?",
        value,
    )
    if not match:
        raise AssetCodeError("代码应为 6 位数字，可带 SH/SZ/BJ/OF 前缀或后缀")
    return match.group(1)


def display_code(code: str, asset_type: str | None = None) -> str:
    """把内部代码转为用户看到的 6 位代码。"""
    value = str(code or "").strip().upper()
    if (asset_type or "").lower() == "fund" and value.startswith("OF"):
        return value[2:]
    if value.startswith("OF") and len(value) == 8 and value[2:].isdigit():
        return value[2:]
    return value


def infer_market(six_code: str, asset_type: str = "stock",
                 user_market: str | None = "auto") -> str:
    """推断交易市场。

    深市证券包含 0/1/2/3 开头，尤其 159xxx ETF；这里必须保留 1 开头，
    否则会出现 ETF 被错误发往沪市的问题。
    """
    if asset_type == "fund":
        return "OF"

    requested = str(user_market or "auto").strip().upper()
    if requested in _MARKETS:
        if requested == "OF" and asset_type != "fund":
            raise AssetCodeError("场内股票/ETF 不能使用 OF 市场")
        return requested

    # 北交所优先匹配 92，避免被沪市 9 开头规则抢先识别。
    if six_code.startswith(("4", "8", "92")):
        return "BJ"
    if six_code.startswith(("5", "6", "9")):
        return "SH"
    if six_code.startswith(("0", "1", "2", "3")):
        return "SZ"
    return "SH"


def canonicalize_asset(raw_code: str, asset_type: str | None = "stock",
                       market: str | None = "auto") -> CanonicalAsset:
    """生成数据库内部代码和最终市场。"""
    normalized_type = normalize_asset_type(asset_type)
    six_code = extract_six_digit_code(raw_code)
    normalized_market = infer_market(six_code, normalized_type, market)
    internal_code = f"OF{six_code}" if normalized_type == "fund" else six_code
    return CanonicalAsset(
        code=internal_code,
        display_code=six_code,
        asset_type=normalized_type,
        market=normalized_market,
    )


def market_prefix(code: str, user_market: str = "auto",
                  asset_type: str = "stock") -> str:
    """返回新浪/腾讯行情所需的 sh/sz/bj 小写前缀。"""
    six_code = display_code(code, asset_type)
    return infer_market(six_code, asset_type, user_market).lower()

