# Japanese search tie-breaker

The bundled rank-model.json was produced by WantsAndNeeds from Japanese records of the Amazon Science Shopping Queries (ESCI) dataset. It contains aggregate scalar weights, no queries, product titles, ASINs or browsing records. In the app, it can break selected text-ranking ties in electronics, hobby and books. Exact matching, product codes, required conditions and budgets take precedence.

- Source: https://github.com/amazon-science/esci-data/tree/7916cdf6ab75a462e77f20ab40428a10923998d5
- License: Apache-2.0. The original LICENSE and NOTICE are alongside these weights.
- The demo headphone pricing model is separate. It was fitted to 85 fictional headphone-body prices in the WantsAndNeeds demonstration inventory.
