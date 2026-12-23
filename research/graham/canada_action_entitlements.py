"""Documented Canadian entitlements separated from settled cash and live holdings."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

D=Decimal

@dataclass(frozen=True)
class Terms:
    kind: str
    currency: Optional[str]=None
    cash_per_share: Optional[D]=None
    share_ratio: Optional[D]=None
    successor: Optional[str]=None
    cashless_round_down: bool=False
    rights_per_share: Optional[D]=None
    evidence: str=""

@dataclass(frozen=True)
class Claims:
    parent_shares_remaining: int
    cash_currency: Optional[str]
    cash_receivable: Optional[D]
    successor: Optional[str]
    successor_whole: int
    unresolved_fraction: Optional[D]
    rights: Optional[D]
    # Legal entitlement is not a cash balance, delivery confirmation or price.


def entitlement(terms,shares):
    if type(shares) is not int or shares<=0 or not terms.evidence:
        raise ValueError("Requires a documented action and positive original whole shares")
    if terms.kind not in {"exchange","cash_merger","mixed_merger","spinoff","split","distribution","extinguished"}:
        raise ValueError("Unverified event type")
    if terms.kind=="extinguished":
        return Claims(0,None,None,None,0,None,None)
    if terms.cash_per_share is not None and (terms.cash_per_share<0 or not terms.currency):
        raise ValueError("Do not infer the cash currency or positive value")
    if terms.kind in {"cash_merger","mixed_merger","distribution"} and terms.cash_per_share is None:
        raise ValueError("Documented cash terms required")
    ratio=terms.share_ratio
    if terms.kind in {"exchange","mixed_merger","spinoff","split"} and (ratio is None or ratio<=0 or not terms.successor):
        raise ValueError("Documented successor and ratio required")
    total=shares*ratio if ratio is not None else D(0)
    whole=int(total)
    fraction=total-whole
    keep=shares if terms.kind in {"spinoff","distribution"} else 0
    return Claims(keep,terms.currency,shares*terms.cash_per_share if terms.cash_per_share is not None else None,
                  terms.successor,whole,fraction if fraction and not terms.cashless_round_down else None,
                  shares*terms.rights_per_share if terms.rights_per_share is not None else None)
