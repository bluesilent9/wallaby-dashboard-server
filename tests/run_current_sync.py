import sys,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root),str(root/'tests')]
names=['test_wallet_server37','test_wallet_server36','test_wallet_server35','test_wallet_server34','test_wallet_server33','test_wallet_server32','test_wallet_server31.Salaries','test_wallet_server31.RestoreControls','test_wallet_server30','test_wallet_server27','test_wallet_server26','test_wallet_server25','test_build5','test_balance_identity','test_build82.SavedOwnership','test_wallet_server24','test_build72.Refresh','test_build80.GroupedApproval','test_wallet_server23','test_build43.SavedViews','test_wallet_server22','test_wallet_server21','test_wallet_server20','test_wallet_server19','test_build18','test_build34','test_build39','test_build40','test_wallet_server2.Relay','test_wallet_server11','test_wallet_server10','test_wallet_server15.FirstIdentity','test_build12','test_build33.PublicIdentityCache','test_build54.Responsiveness.test_identity_reply_is_accepted_without_running_routine_sync_reconciliation','test_build65']
r=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromNames(names));sys.exit(not r.wasSuccessful())
