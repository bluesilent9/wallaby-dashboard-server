"""Total retained cost, multi-BTC holdings and display-only quote changes."""
import copy,unittest
from decimal import Decimal as D
from wallet_valuation import revalue

class CostUnits(unittest.TestCase):
 def test_total_cost_is_not_a_per_coin_quote_and_repricing_never_changes_parcels(self):
  for fund in (False,True):
   with self.subTest(smsf=fund):
    lots=[{'quantity_btc':'1','cost_aud':'175000'},{'quantity_btc':'.25','cost_aud':'42500'}]
    quantity=sum((D(p['quantity_btc']) for p in lots),D(0));cost=sum((D(p['cost_aud']) for p in lots),D(0))
    original={'balances':{'wallets':[{'btc':str(quantity),'cash_aud':'0','cost_basis_aud':str(cost),'smsf':fund,'planning_lots':lots}]}}
    before=copy.deepcopy(original)
    for price,gain in [('110000','-80000'),('94000','-100000'),('180000','7500')]:
     updated=revalue(original,{'aud_per_btc':price,'observed_utc':'2026-11-01T00:00:00Z','source':'Fixture'})['balances']['wallets'][0]
     self.assertEqual(D(updated['unrealised_gain_aud']),D(gain));self.assertEqual(updated['cost_basis_aud'],'217500');self.assertEqual(updated['planning_lots'],lots)
     self.assertEqual(updated['state'],'profit' if D(gain)>0 else 'loss')
    self.assertEqual(original,before)
if __name__=='__main__':unittest.main()
