# SOP: RFQ poller stuck
1. Check lag: kubectl -n rfq logs deploy/rfq-poller --tail=50
2. Restart: kubectl -n rfq rollout restart deploy/rfq-poller
