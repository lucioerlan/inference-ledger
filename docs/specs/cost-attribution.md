# Reproduce the provider estimate at a day version

After a delayed usage event, an operator must be able to explain which models made up the earlier provider estimate. Today's price catalog and the latest daily projection may both differ from the values used then.

## Reader contract

`GET /v1/days/{day}/attribution` returns the committed day version, charge totals, invoice variance and the model with its token counts, number of attempts and charge for each usage group. An optional positive `version` pins an earlier receipt. Costs and token totals use decimal strings. A page has at most 50 models. A continuation must carry the version, day and the previous page's final model.

## Acceptance criteria

- Select the requested receipt and aggregate its journal prefix at one SQL snapshot. Use stored charges from usage receipts only.
- Return a bounded page in a deterministic bytewise model order. Late usage never moves a pinned page. A page after the last model is empty.
- A finance-only prefix returns an empty model list and the original receipt totals. Corrections replace infrastructure or invoice totals without entering model costs.
- Reader scope and tenant row security apply. Unknown versions and missing days return the same 404. An unpinned continuation returns 422.
- Validate the sum of model costs and journal continuity against the pinned receipt before returning any breakdown. Fail closed on disagreement.
