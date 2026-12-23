"""Whole-share execution cost arithmetic, no signals or historical returns."""
from argparse import ArgumentParser
from itertools import product
from math import floor
from pathlib import Path
from statistics import median,NormalDist
from audit import P,persist

def cost(budget,mid,fx,spread,slip,commission,conversion,fx_move=0.,usd_reserve=0.05):
    """Both stock sides and conversion sides. An unchanged mid measures friction."""
    usd=budget/fx*(1-conversion)
    half=spread/20000.
    slip=slip/10000.
    buy=mid*(1+half+slip)
    shares=floor((usd-commission)/buy)
    if shares<=0:
        return {"shares":0,"uninvested_cad":budget,"round_trip_loss_cad":None,"gross_breakeven_move":None}
    idle=usd-shares*buy-commission
    sell_scale=1-half-slip
    multiplier=fx*(1+fx_move)*(1-conversion)
    liquidation=(idle+shares*mid*sell_scale-commission-usd_reserve)*multiplier
    breakeven=((budget/multiplier-idle+commission+usd_reserve)/(shares*mid*sell_scale))-1
    return dict(shares=shares,uninvested_cad=idle*fx,round_trip_loss_cad=budget-liquidation,
                gross_breakeven_move=breakeven,
                per_trade_USD_ledger_breakeven=(shares*buy+2*commission+usd_reserve)/(shares*mid*sell_scale)-1)

def main():
    import json
    a=ArgumentParser(description=__doc__)
    a.add_argument("evidence",type=Path)
    a.add_argument("out",type=Path)
    o=a.parse_args()
    v=json.loads(o.evidence.read_text())
    spreads=[x["descriptive_spread_bps"] for x in v["quotes"]["rows"].values()
             if x["descriptive_spread_bps"] is not None]
    spread=median(spreads)
    cost_assumptions=P["design_if_admitted"]
    # Normalized FX constant for transparent break-even examples, not a live executable FX quote.
    examples=[]
    for budget,price,f,s,c,move in product((2500,5000),(25,100,250,500),
            cost_assumptions["foreign_exchange_bps_each_conversion_side"],
            cost_assumptions["slippage_bps_per_side_above_displayed_spread"],
            cost_assumptions["fee_usd_per_side"],(0,-.02,.02)):
        examples.append(dict(budget_cad=budget,mid_usd=price,fx_fee_bps_each=f,slippage_bps_side=s,
                      commission_usd_side=c,fx_change=move,**cost(budget,price,1.40,spread,s,c,f/10000,move)))
    g=P["evaluation_minimum"] if "evaluation_minimum" in P else cost_assumptions["evaluation_minimum"]
    from math import ceil
    alpha=.05/9
    observations=ceil(((NormalDist().inv_cdf(1-alpha/2)+NormalDist().inv_cdf(g["power"]))
                      *g["paired_sd"]/g["target_incremental_net_return_per_5d"])**2*g["cluster_multiplier"])
    persist(o.out,dict(normalized_cad_per_usd=1.40,spread_median_across_symbol_medians_bps=spread,
          sample_size_per_comparison=observations,comparisons=9,examples=examples,
          commission_reserve_sell_usd=.05,
          limitations="Arithmetic from one quote sampling window, hypothetical prices and modeled costs. No fill and no performance inference. If USD is retained, the one-time FX conversions are charged to the life of the sleeve, and FX changes still affect CAD returns."))
    for r in examples:
        if r["budget_cad"]==2500 and r["mid_usd"]==100 and r["slippage_bps_side"]==15 and r["commission_usd_side"]==1 and r["fx_change"]==0:
            print(r)
    print("Required observations",observations)

if __name__=="__main__":
    main()
