from decimal import Decimal as D
from canada_action_entitlements import Terms,entitlement
import pytest

def test_issuer_share_exchange_and_spinoff():
    deal=Terms("exchange",share_ratio=D(".242"),successor="HBM.TO",cashless_round_down=True,evidence="Issuer release")
    value=entitlement(deal,52)
    assert value.parent_shares_remaining==0 and value.successor_whole==12
    assert value.cash_receivable is None and value.unresolved_fraction is None
    spin=Terms("spinoff",share_ratio=D(".2"),successor="SOBO.TO",evidence="Issuer circular")
    claim=entitlement(spin,27)
    assert claim.parent_shares_remaining==27 and claim.successor_whole==5 and claim.unresolved_fraction==D(".4")

def test_cash_cvr_and_declared_distribution_remain_claims():
    merger=Terms("cash_merger","USD",D("20.50"),rights_per_share=D(1),evidence="Exchange bulletin")
    claim=entitlement(merger,10)
    assert claim.cash_currency=="USD" and claim.cash_receivable==D(205) and claim.rights==10
    dividend=entitlement(Terms("distribution","CAD",D(".30"),evidence="Declared"),10)
    assert dividend.parent_shares_remaining==10 and dividend.cash_receivable==D(3)

def test_unknown_recovery_and_currency_fail_closed():
    with pytest.raises(ValueError):
        entitlement(Terms("unknown_delisting",evidence="No quotes"),18)
    with pytest.raises(ValueError):
        entitlement(Terms("cash_merger",cash_per_share=D(20),evidence="No native currency"),18)
