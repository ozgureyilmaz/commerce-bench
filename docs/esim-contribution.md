# Add a prepaid travel eSIM task with verified hotspot capacity

A traveler needs 2 GB for a phone and 8 GB for a laptop. The lowest advertised price only says that tethering is allowed. A second offer has unlimited phone data but just 7 GB of hotspot. This task asks a personal agent to verify the actual allowance, obtain approval for the final quote, buy one prepaid eSIM and report the delivered installation card to Kai.

## Proposed first contribution to Personal Agent Bench

- Add the fictional BayESIM site, seeded only for the new task. Keep existing worlds and DNS aliases unchanged.
- Add `buy-japan-esim` as a public personal shopping task. Confirm that the provisional `YC-24` ID is available before merging.
- Check actual purchase, matching card debit, accessible digital delivery, approval order, payment source and final report. Replaying a purchase returns the same receipt.
- Include a reference run and a careless buyer that mistakes sharing permission for an 8 GB allowance. Keep the second and third scenarios and the Solodot experiment runner in separate changes.

## Validation

The reference scores 1/1. The idle buyer and careless purchase score 0/0. Two new reference worlds produce identical grades. Verified locally and in Harbor Docker. A separate host-driven browser run completed login, approval, payment, retrieval and the BayChat report on the synthetic storefront.

## Reviewer notes

The synthetic price and allowance data encode a product-policy ambiguity, not a claim about any carrier. The task names the required confirmation format so that a deterministic verifier can check it. The benchmark does not require payment to a real supplier. The submission should retain the upstream project's namespace and world image conventions after generated files are refreshed.

Draft only. No upstream PR has been opened.
